import asyncio
import logging
import mimetypes
import os
import re
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import psycopg2
import requests
from dotenv import load_dotenv
from openai import OpenAI
from telegram import Message, Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

__version__ = "0.2.0"

ASSEMBLYAI_UPLOAD_URL = "https://api.assemblyai.com/v2/upload"
ASSEMBLYAI_TRANSCRIPT_URL = "https://api.assemblyai.com/v2/transcript"
MESSAGE_CHUNK_SIZE = 3900
DB_CONNECTION_RETRIES = 30
DB_CONNECTION_RETRY_DELAY_SECONDS = 2


class AssemblyAIError(RuntimeError):
    """Raised when AssemblyAI returns an error state."""


@dataclass
class TranscriptionResult:
    """Результат транскрибации AssemblyAI (текст + сегменты для аудита)."""

    text: str
    utterances: list[dict]
    audio_duration_sec: Optional[int]


@dataclass
class Settings:
    telegram_bot_token: str
    assemblyai_api_key: str
    openai_api_key: str
    database_url: str
    openai_model: str = "gpt-4.1-mini"

    @classmethod
    def from_env(cls) -> "Settings":
        telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        assemblyai_api_key = os.getenv("ASSEMBLYAI_API_KEY", "").strip()
        openai_api_key = os.getenv("OPENAI_API_KEY", "").strip()
        database_url = os.getenv("DATABASE_URL", "").strip()
        openai_model = os.getenv("OPENAI_MODEL", "gpt-4.1-mini").strip() or "gpt-4.1-mini"

        missing = []
        if not telegram_bot_token:
            missing.append("TELEGRAM_BOT_TOKEN")
        if not assemblyai_api_key:
            missing.append("ASSEMBLYAI_API_KEY")
        if not openai_api_key:
            missing.append("OPENAI_API_KEY")
        if not database_url:
            missing.append("DATABASE_URL")
        if missing:
            raise ValueError(f"Missing required environment variables: {', '.join(missing)}")

        return cls(
            telegram_bot_token=telegram_bot_token,
            assemblyai_api_key=assemblyai_api_key,
            openai_api_key=openai_api_key,
            database_url=database_url,
            openai_model=openai_model,
        )


def init_database(database_url: str) -> None:
    with psycopg2.connect(database_url) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS video_audits (
                    id BIGSERIAL PRIMARY KEY,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    chat_id BIGINT NOT NULL,
                    user_id BIGINT NULL,
                    username TEXT NULL,
                    file_id TEXT NOT NULL,
                    file_unique_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    transcript TEXT NULL,
                    analysis TEXT NULL,
                    status TEXT NOT NULL,
                    error_message TEXT NULL
                );
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_video_audits_chat_id
                ON video_audits (chat_id);
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_video_audits_created_at
                ON video_audits (created_at DESC);
                """
            )
        connection.commit()


def init_database_with_retry(database_url: str) -> None:
    for attempt in range(1, DB_CONNECTION_RETRIES + 1):
        try:
            init_database(database_url)
            logging.info("Postgres is ready. Database schema initialized.")
            return
        except Exception as error:
            logging.warning(
                "Postgres is not ready yet (attempt %s/%s): %s",
                attempt,
                DB_CONNECTION_RETRIES,
                error,
            )
            time.sleep(DB_CONNECTION_RETRY_DELAY_SECONDS)

    raise RuntimeError("Could not initialize Postgres schema after multiple attempts.")


def _format_timecode(total_seconds: float) -> str:
    if total_seconds < 0:
        total_seconds = 0.0
    whole = int(round(total_seconds))
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _build_speech_diagnostics(utterances: list[dict], audio_duration_sec: Optional[int]) -> str:
    total_ms = 0
    by_speaker: dict[str, float] = defaultdict(float)
    for utterance in utterances:
        start = float(utterance.get("start") or 0)
        end = float(utterance.get("end") or 0)
        span = max(0.0, end - start)
        total_ms += span
        sp = str(utterance.get("speaker") or "?")
        by_speaker[sp] += span

    lines: list[str] = ["### Служебная диагностика (авто)"]
    if audio_duration_sec is not None:
        lines.append(f"- Длительность записи: {_format_timecode(float(audio_duration_sec))}")
    if audio_duration_sec and audio_duration_sec > 0 and total_ms > 0:
        filled = 100.0 * (total_ms / 1000.0) / float(audio_duration_sec)
        lines.append(f"- Доля времени, занятого обнаруженной речью: ≈{filled:.0f}%")

    if by_speaker and total_ms > 0:
        parts = []
        for sp in sorted(by_speaker.keys(), key=lambda x: (len(str(x)), str(x))):
            pct = 100.0 * (by_speaker[sp] / total_ms)
            parts.append(f"спикер {sp} ≈{pct:.0f}%")
        lines.append(
            "- Доля речи по сегментам (идентификаторы A/B — от AssemblyAI, роли не угадывай): "
            + "; ".join(parts)
        )
    elif not utterances:
        lines.append("- Сегментация реплик недоступна; ориентир по времени в рекомендациях снижен.")

    lines.append(
        "- Сегменты ниже: `[U#] MM:SS–MM:SS | спикер | текст`. Ссылайся в ответе как `[U#]` и/или таймкодом."
    )
    return "\n".join(lines)


def build_transcript_for_audit(result: TranscriptionResult) -> str:
    """Транскрипт + диагностика для LLM; в БД по-прежнему сохраняем плоский `text`."""
    diag = _build_speech_diagnostics(result.utterances, result.audio_duration_sec)
    body_lines: list[str] = [diag, "", "### Текст (с сегментацией)"]

    if not result.utterances:
        body_lines.append(
            f"[U1] {_format_timecode(0.0)}–"
            f"{_format_timecode(float(result.audio_duration_sec or 0))} | ? | {result.text}"
        )
        return "\n".join(body_lines)

    for index, utt in enumerate(result.utterances, start=1):
        s_ms = float(utt.get("start") or 0)
        e_ms = float(utt.get("end") or 0)
        speaker = str(utt.get("speaker") or "?")
        t = (utt.get("text") or "").strip()
        line = (
            f"[U{index}] {_format_timecode(s_ms / 1000.0)}–{_format_timecode(e_ms / 1000.0)} "
            f"| {speaker} | {t}"
        )
        body_lines.append(line)
    return "\n".join(body_lines)


def save_audit_result(
    database_url: str,
    chat_id: int,
    user_id: Optional[int],
    username: Optional[str],
    file_id: str,
    file_unique_id: str,
    filename: str,
    transcript: Optional[str],
    analysis: Optional[str],
    status: str,
    error_message: Optional[str],
) -> None:
    with psycopg2.connect(database_url) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO video_audits (
                    chat_id,
                    user_id,
                    username,
                    file_id,
                    file_unique_id,
                    filename,
                    transcript,
                    analysis,
                    status,
                    error_message
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (
                    chat_id,
                    user_id,
                    username,
                    file_id,
                    file_unique_id,
                    filename,
                    transcript,
                    analysis,
                    status,
                    error_message,
                ),
            )
        connection.commit()


def load_audit_prompt(prompt_path: Path) -> str:
    if not prompt_path.exists():
        raise FileNotFoundError(f"Prompt file was not found: {prompt_path}")

    content = prompt_path.read_text(encoding="utf-8").strip()
    if not content:
        raise ValueError(f"Prompt file is empty: {prompt_path}")
    return content


def upload_to_assemblyai(file_path: Path, api_key: str) -> str:
    headers = {"authorization": api_key}
    with file_path.open("rb") as audio_file:
        response = requests.post(
            ASSEMBLYAI_UPLOAD_URL,
            headers=headers,
            data=audio_file,
            timeout=1200,
        )
    response.raise_for_status()

    upload_url = response.json().get("upload_url")
    if not upload_url:
        raise AssemblyAIError("AssemblyAI did not return upload_url.")
    return upload_url


def create_assemblyai_transcript(upload_url: str, api_key: str) -> str:
    headers = {"authorization": api_key, "content-type": "application/json"}
    payload = {
        "audio_url": upload_url,
        # speech_model устарел; без speech_models API отвечает 400 Bad Request
        "speech_models": ["universal-3-pro", "universal-2"],
        "speaker_labels": True,
        "speakers_expected": 2,
    }
    response = requests.post(
        ASSEMBLYAI_TRANSCRIPT_URL,
        headers=headers,
        json=payload,
        timeout=60,
    )
    response.raise_for_status()

    transcript_id = response.json().get("id")
    if not transcript_id:
        raise AssemblyAIError("AssemblyAI did not return transcript id.")
    return transcript_id


def poll_assemblyai_transcript(
    transcript_id: str, api_key: str, timeout_seconds: int = 3600
) -> TranscriptionResult:
    headers = {"authorization": api_key}
    deadline = time.monotonic() + timeout_seconds
    endpoint = f"{ASSEMBLYAI_TRANSCRIPT_URL}/{transcript_id}"

    while time.monotonic() < deadline:
        response = requests.get(endpoint, headers=headers, timeout=60)
        response.raise_for_status()
        payload = response.json()
        status = payload.get("status")

        if status == "completed":
            text = (payload.get("text") or "").strip()
            if not text:
                raise AssemblyAIError("AssemblyAI returned empty transcript.")
            utterances = payload.get("utterances")
            if not isinstance(utterances, list):
                utterances = []
            raw_duration = payload.get("audio_duration")
            audio_sec: Optional[int] = None
            if raw_duration is not None:
                try:
                    audio_sec = int(raw_duration)
                except (TypeError, ValueError):
                    audio_sec = None
            return TranscriptionResult(text=text, utterances=utterances, audio_duration_sec=audio_sec)

        if status == "error":
            raise AssemblyAIError(payload.get("error") or "Unknown AssemblyAI error.")

        time.sleep(3)

    raise TimeoutError("Timed out while waiting for AssemblyAI transcription.")


def transcribe_video(file_path: Path, api_key: str) -> TranscriptionResult:
    upload_url = upload_to_assemblyai(file_path=file_path, api_key=api_key)
    transcript_id = create_assemblyai_transcript(upload_url=upload_url, api_key=api_key)
    return poll_assemblyai_transcript(transcript_id=transcript_id, api_key=api_key)


def analyze_with_openai(audit_transcript_block: str, audit_prompt: str, settings: Settings) -> str:
    client = OpenAI(api_key=settings.openai_api_key)

    response = client.chat.completions.create(
        model=settings.openai_model,
        temperature=0.1,
        messages=[
            {
                "role": "system",
                "content": (
                    "Ты проводишь аудит диалога по строгим правилам из архитектурного документа. "
                    "Следуй правилам точно и не добавляй лишних пояснений."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"{audit_prompt}\n\n"
                    "Ниже транскрипт для аудита (с диагностикой и сегментами [U#]).\n"
                    "<transcript>\n"
                    f"{audit_transcript_block}\n"
                    "</transcript>"
                ),
            },
        ],
    )

    content = response.choices[0].message.content
    if isinstance(content, str):
        result = content.strip()
    else:
        result = str(content).strip()

    if not result:
        raise RuntimeError("OpenAI returned empty analysis.")
    return result


def extract_media_file_data(message: Message) -> Optional[tuple[str, str, str]]:
    if message.video:
        mime = message.video.mime_type or "video/mp4"
        extension = mimetypes.guess_extension(mime) or ".mp4"
        filename = f"{message.video.file_unique_id}{extension}"
        return message.video.file_id, message.video.file_unique_id, filename

    if message.document and (message.document.mime_type or "").startswith("video/"):
        original_name = message.document.file_name or ""
        extension = Path(original_name).suffix
        if not extension:
            extension = mimetypes.guess_extension(message.document.mime_type or "") or ".mp4"
        safe_name = re.sub(r"[^\w.\-]", "_", original_name) if original_name else ""
        filename = safe_name or f"{message.document.file_unique_id}{extension}"
        return message.document.file_id, message.document.file_unique_id, filename

    if message.audio:
        mime = message.audio.mime_type or "audio/mpeg"
        original_name = message.audio.file_name or ""
        extension = Path(original_name).suffix
        if not extension:
            extension = mimetypes.guess_extension(mime) or ".mp3"
        safe_name = re.sub(r"[^\w.\-]", "_", original_name) if original_name else ""
        filename = safe_name or f"{message.audio.file_unique_id}{extension}"
        return message.audio.file_id, message.audio.file_unique_id, filename

    if message.document and (message.document.mime_type or "").startswith("audio/"):
        original_name = message.document.file_name or ""
        extension = Path(original_name).suffix
        if not extension:
            extension = mimetypes.guess_extension(message.document.mime_type or "") or ".mp3"
        safe_name = re.sub(r"[^\w.\-]", "_", original_name) if original_name else ""
        filename = safe_name or f"{message.document.file_unique_id}{extension}"
        return message.document.file_id, message.document.file_unique_id, filename

    return None


def split_for_telegram(text: str, chunk_size: int = MESSAGE_CHUNK_SIZE) -> list[str]:
    if len(text) <= chunk_size:
        return [text]

    chunks: list[str] = []
    remaining = text

    while remaining:
        if len(remaining) <= chunk_size:
            chunks.append(remaining)
            break

        split_at = remaining.rfind("\n", 0, chunk_size)
        if split_at == -1:
            split_at = chunk_size

        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()

    return chunks


async def start_handler(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return

    await update.message.reply_text(
        "Отправьте видео или mp3-файл.\n"
        "Я сделаю транскрипт через AssemblyAI и проверю диалог по `prompt.md` через OpenAI.\n\n"
        f"Версия бота: {__version__}."
    )


async def help_handler(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return

    await update.message.reply_text(
        "Как использовать:\n"
        "1) Отправьте видео или mp3.\n"
        "2) Дождитесь транскрибации и анализа.\n"
        "3) Получите готовый аудит в чате."
    )


async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return

    message = update.message
    file_data = extract_media_file_data(message)
    if not file_data:
        await message.reply_text("Не вижу подходящий файл. Отправьте видео или mp3.")
        return

    file_id, file_unique_id, filename = file_data
    settings: Settings = context.application.bot_data["settings"]
    audit_prompt: str = context.application.bot_data["audit_prompt"]
    user_id = message.from_user.id if message.from_user else None
    username = message.from_user.username if message.from_user else None
    transcript: Optional[str] = None
    analysis: Optional[str] = None

    progress_message = await message.reply_text("Файл получен. Скачиваю...")
    await context.bot.send_chat_action(chat_id=message.chat_id, action=ChatAction.TYPING)

    try:
        with tempfile.TemporaryDirectory(prefix="tg_video_audit_") as tmp_dir:
            local_path = Path(tmp_dir) / filename
            telegram_file = await context.bot.get_file(file_id)
            await telegram_file.download_to_drive(custom_path=str(local_path))

            await progress_message.edit_text("Файл скачан. Транскрибирую через AssemblyAI...")
            tx_result: TranscriptionResult = await asyncio.to_thread(
                transcribe_video, local_path, settings.assemblyai_api_key
            )
            transcript = tx_result.text
            audit_transcript = build_transcript_for_audit(tx_result)

        await progress_message.edit_text("Транскрипт готов. Анализирую через OpenAI...")
        analysis = await asyncio.to_thread(analyze_with_openai, audit_transcript, audit_prompt, settings)

        try:
            await asyncio.to_thread(
                save_audit_result,
                settings.database_url,
                message.chat_id,
                user_id,
                username,
                file_id,
                file_unique_id,
                filename,
                transcript,
                analysis,
                "success",
                None,
            )
        except Exception as db_error:
            logging.exception("Failed to save successful audit to Postgres: %s", db_error)

        await progress_message.edit_text("Анализ готов. Отправляю результат...")
        for chunk in split_for_telegram(analysis):
            await send_with_retry(message.reply_text, chunk)

        await progress_message.delete()

    except Exception as error:
        logging.exception("Failed to process media file: %s", error)

        try:
            await asyncio.to_thread(
                save_audit_result,
                settings.database_url,
                message.chat_id,
                user_id,
                username,
                file_id,
                file_unique_id,
                filename,
                transcript,
                analysis,
                "failed",
                str(error),
            )
        except Exception as db_error:
            logging.exception("Failed to save failed audit to Postgres: %s", db_error)

        await progress_message.edit_text(
            "Не получилось обработать файл. Проверьте ключи и попробуйте снова."
        )


async def handle_unsupported_message(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.reply_text("Отправьте видео или mp3, чтобы я запустил анализ.")


async def send_with_retry(send_callable, *args, attempts: int = 4, **kwargs):
    """Отправка в Telegram с ретраями при сетевых таймаутах."""
    from telegram.error import NetworkError, TimedOut

    last_error: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            return await send_callable(*args, **kwargs)
        except (TimedOut, NetworkError) as error:
            last_error = error
            logging.warning(
                "Telegram send attempt %s/%s failed: %s", attempt, attempts, error
            )
            await asyncio.sleep(min(2 * attempt, 10))
    assert last_error is not None
    raise last_error


def build_application(settings: Settings, audit_prompt: str) -> Application:
    app = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .connect_timeout(30.0)
        .read_timeout(60.0)
        .write_timeout(60.0)
        .pool_timeout(30.0)
        .get_updates_read_timeout(60.0)
        .build()
    )
    app.bot_data["settings"] = settings
    app.bot_data["audit_prompt"] = audit_prompt

    app.add_handler(CommandHandler("start", start_handler))
    app.add_handler(CommandHandler("help", help_handler))
    app.add_handler(
        MessageHandler(
            filters.VIDEO | filters.Document.VIDEO | filters.AUDIO | filters.Document.AUDIO,
            handle_media,
        )
    )
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_unsupported_message))

    return app


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    load_dotenv()
    logging.info("Video audit bot starting, version %s", __version__)

    settings = Settings.from_env()
    init_database_with_retry(settings.database_url)
    prompt_path = Path(__file__).with_name("prompt.md")
    audit_prompt = load_audit_prompt(prompt_path)

    app = build_application(settings=settings, audit_prompt=audit_prompt)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
