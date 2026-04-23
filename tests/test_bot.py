"""Unit-тесты логики бота без внешних API (адекватность конвейера и промпта)."""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Корень проекта: stt_analyse-main/
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import bot  # noqa: E402


class TestVersion(unittest.TestCase):
    def test_bumped_semver(self) -> None:
        self.assertEqual(bot.__version__, "0.2.0")


def _settings_stub() -> bot.Settings:
    return bot.Settings(
        telegram_bot_token="t",
        assemblyai_api_key="a",
        openai_api_key="o",
        database_url="postgresql://u:p@localhost:5432/db",
        openai_model="gpt-4.1-mini",
    )


class TestFormatTimecode(unittest.TestCase):
    def test_mm_ss(self) -> None:
        self.assertEqual(bot._format_timecode(65.0), "01:05")

    def test_hms(self) -> None:
        self.assertEqual(bot._format_timecode(3661.0), "1:01:01")

    def test_negative(self) -> None:
        self.assertEqual(bot._format_timecode(-1.0), "00:00")


class TestSpeechDiagnostics(unittest.TestCase):
    def test_two_speakers_50_50(self) -> None:
        utt = [
            {"start": 0, "end": 30_000, "speaker": "A", "text": "A"},
            {"start": 30_000, "end": 60_000, "speaker": "B", "text": "B"},
        ]
        d = bot._build_speech_diagnostics(utt, 60)
        self.assertIn("01:00", d)
        self.assertIn("≈100%", d)  # 60s speech in 60s file
        self.assertIn("спикер A ≈50%", d)
        self.assertIn("спикер B ≈50%", d)

    def test_empty_utterances_note(self) -> None:
        d = bot._build_speech_diagnostics([], 120)
        self.assertIn("02:00", d)
        self.assertIn("Сегментация реплик недоступна", d)


class TestBuildTranscriptForAudit(unittest.TestCase):
    def test_numbered_utterances(self) -> None:
        res = bot.TranscriptionResult(
            text="full",
            utterances=[
                {
                    "start": 0,
                    "end": 12_000,
                    "speaker": "A",
                    "text": "Здравствуйте, компания X.",
                },
            ],
            audio_duration_sec=200,
        )
        out = bot.build_transcript_for_audit(res)
        self.assertIn("[U1] 00:00–00:12 | A | Здравствуйте, компания X.", out)
        self.assertIn("### Служебная диагностика (авто)", out)
        self.assertIn("### Текст (с сегментацией)", out)
        self.assertIn("03:20", out)  # 200s duration line

    def test_fallback_no_utterances(self) -> None:
        res = bot.TranscriptionResult(
            text="Только плоский текст",
            utterances=[],
            audio_duration_sec=90,
        )
        out = bot.build_transcript_for_audit(res)
        self.assertIn("[U1] 00:00–01:30 | ? | Только плоский текст", out)
        self.assertIn("Сегментация реплик недоступна", out)


class TestSplitForTelegram(unittest.TestCase):
    def test_no_split(self) -> None:
        self.assertEqual(bot.split_for_telegram("abc", chunk_size=10), ["abc"])

    def test_splits_on_newline(self) -> None:
        text = "a\n" * 2000
        chunks = bot.split_for_telegram(text, chunk_size=50)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 50 for c in chunks[:-1]) or len(chunks) == 1)


class TestLoadAuditPrompt(unittest.TestCase):
    def test_loads(self) -> None:
        p = _ROOT / "prompt.md"
        s = bot.load_audit_prompt(p)
        self.assertGreater(len(s), 500)
        for tag in (
            "<quality_scale>",
            "<criterion_glossary>",
            "РАЗМЫТО",
            "Служебная диагностика (авто)",
        ):
            self.assertIn(tag, s, msg=f"ожидался фрагмент {tag!r}")


class TestAnalyzeWithOpenai(unittest.TestCase):
    @patch("bot.OpenAI")
    def test_sends_block_with_speaker_segments(self, mock_openai: MagicMock) -> None:
        mock_client = MagicMock()
        mock_openai.return_value = mock_client
        mock_client.chat.completions.create.return_value = MagicMock(
            choices=[MagicMock(message=MagicMock(content="OK"))]
        )
        block = bot.build_transcript_for_audit(
            bot.TranscriptionResult(
                text="x",
                utterances=[
                    {"start": 0, "end": 1000, "speaker": "A", "text": "тест"},
                ],
                audio_duration_sec=5,
            )
        )
        out = bot.analyze_with_openai(block, "INSTRUCTIONS", _settings_stub())
        self.assertEqual(out, "OK")
        call_kw = mock_client.chat.completions.create.call_args.kwargs
        self.assertEqual(call_kw.get("model"), "gpt-4.1-mini")
        user = call_kw["messages"][1]["content"]
        self.assertIn("INSTRUCTIONS", user)
        self.assertIn("[U1]", user)
        self.assertIn("<transcript>", user)


if __name__ == "__main__":
    unittest.main()
