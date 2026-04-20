"""Сборка домашнего задания: DOCX + PDF (через docx2pdf, нужен установленный Microsoft Word)."""
from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt


def add_heading(doc: Document, text: str, level: int = 1) -> None:
    doc.add_heading(text, level=level)


def add_para(doc: Document, text: str, bold: bool = False) -> None:
    p = doc.add_paragraph()
    run = p.add_run(text)
    run.bold = bold
    run.font.size = Pt(11)


def add_bullet(doc: Document, text: str) -> None:
    doc.add_paragraph(text, style="List Bullet")


def monospace_block(doc: Document, text: str) -> None:
    for line in text.splitlines():
        p = doc.add_paragraph(line)
        for r in p.runs:
            r.font.name = "Courier New"
            r.font.size = Pt(9)


def build_docx(docx_path: Path, prompt_text: str) -> None:
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    title = doc.add_heading(
        "PEcb10. Домашнее задание: промпт, Docker и модернизация бота",
        0,
    )
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    add_para(
        doc,
        "Курс: практический кейс — автоматический анализ видео-встречи. "
        "Документ объединяет обязательную часть (адаптация prompt.md), описание правок в коде после отладки "
        "и дополнительное задание (локальный запуск в Docker). В конце — шаблон комментария и место для скриншота. "
        "Приложение — актуальный prompt.md.",
    )
    doc.add_paragraph()

    add_heading(doc, "1. Структура промпта (ключевые блоки)", 1)
    blocks = [
        ("<role>", "Роль модели, тон и компетенция."),
        ("<task_objective>", "Цель аудита: объект, глубина проверки, формат обратной связи."),
        ("<internal_criteria>", "11 расширенных метрик с правилом «нет в явном виде = нет»."),
        ("<audit_process>", "Как сканировать транскрипт и фиксировать пропуски по одному."),
        ("<core_instructions>", "Вступление, идеальный случай, заголовок списка, шаблон строки рекомендации."),
        ("<constraints_and_negations>", "Запреты по лексике, лимит длины, род, полнота списка."),
        ("<output_format_rules>", "Markdown и маркированный список."),
    ]
    for tag, desc in blocks:
        p = doc.add_paragraph(style="List Bullet")
        p.add_run(f"{tag}: ").bold = True
        p.add_run(desc)

    add_heading(doc, "2. Выбранный сценарий", 1)
    add_para(
        doc,
        "Аудит транскрипта холодного звонка менеджера по продажам (первый контакт): "
        "структура разговора, квалификация, ценность, возражения, следующий шаг и этика завершения.",
    )

    add_heading(doc, "3. Проектирование изменений (11 критериев)", 1)
    add_para(doc, "Исходные HR-критерии (ввод в должность) заменены на метрики звонка:", bold=True)
    for line in [
        "Представление и контекст; Согласие на разговор.",
        "Выяснение ситуации; Боль и потребность; Ценность для клиента.",
        "Работа с возражениями; Диалог, а не монолог; Факты и опора.",
        "Следующий шаг; Фиксация договорённостей; Завершение разговора.",
    ]:
        add_bullet(doc, line)
    add_para(
        doc,
        "В <audit_process> пропуском считается отсутствие элемента, пустая формулировка или "
        "несоответствие функции в звонке. В <core_instructions> шаблон рекомендации приведён к форме "
        "«элемента в разговоре» вместо «обсуждения темы».",
    )

    add_heading(doc, "4. Обоснование", 1)
    add_para(
        doc,
        "HR-метрики не отражают цели холодного звонка и провоцируют ложные замечания. "
        "Новые 11 пунктов повторяют логику первого касания при сохранении XML, ограничений по словам, "
        "коротких рекомендаций и Markdown — ответ модели остаётся строгим и сопоставимым с исходным заданием курса.",
    )

    add_heading(doc, "5. Итоговый отчёт", 1)
    add_para(
        doc,
        "Я выделил в prompt.md блоки <role>, <task_objective>, <internal_criteria>, <audit_process>, "
        "<core_instructions>, <constraints_and_negations> и <output_format_rules> и адаптировал документ "
        "под сценарий аудита холодного звонка менеджера. Одиннадцать исходных критериев ввода в должность "
        "заменены на метрики первого контакта: от представления и согласия на разговор до следующего шага "
        "и культуры завершения. В процессе аудита уточнил критерий пропуска под речь в звонке, а в инструкциях "
        "по формату заменил шаблон рекомендации с «обсуждения темы» на «элемента в разговоре», чтобы обратная связь "
        "была по делу для телефонии. Ограничения по лексике, длине фраз, роду и Markdown не менял, чтобы модель "
        "по-прежнему выдавала строгий единообразный список. Цель правок — заставить модель оценивать продажи "
        "и структуру диалога, а не HR-встречу, без потери управляемости промпта.",
    )

    add_heading(doc, "6. Что сделано и что модернизировано в проекте", 1)
    add_para(doc, "Помимо адаптации prompt.md под сценарий холодного звонка в коде бота внесены правки:", bold=True)
    for line in [
        "AssemblyAI: устаревший параметр speech_model: \"best\" заменён на speech_models: "
        "[\"universal-3-pro\", \"universal-2\"] — без этого API возвращал 400 Bad Request при создании транскрипта.",
        "Telegram: увеличены таймауты HTTP-клиента (connect/read/write/pool, get_updates_read) — по умолчанию "
        "read_timeout 5 с не хватало при отправке длинного ответа.",
        "Telegram: добавлена функция send_with_retry с повторными попытками при TimedOut и NetworkError при "
        "отправке чанков анализа пользователю.",
        "Организация репозитория: сгенерированные DOCX/PDF для сдачи выводятся в папку homework_pecb10/ "
        "(папка добавлена в .gitignore).",
    ]:
        add_bullet(doc, line)
    add_para(
        doc,
        "После изменений цепочка «загрузка файла → AssemblyAI → OpenAI → ответ в чат» отрабатывает стабильно "
        "при docker compose up --build.",
    )

    add_heading(doc, "7. Дополнительное задание (локально и Docker)", 1)
    add_para(
        doc,
        "Ниже — чеклист по методичке: подготовка окружения, переменные, сборка, тест и работа с ошибками.",
    )
    for line in [
        "Скачать файлы проекта; установить Docker и Docker Compose; иметь редактор для правок.",
        "Скопировать .env.example в .env; заполнить TELEGRAM_BOT_TOKEN, ASSEMBLYAI_API_KEY, OPENAI_API_KEY; "
        "для Docker строка DATABASE_URL в compose переопределяется на хост db (см. docker-compose.yml).",
        "В каталоге проекта выполнить: docker compose up --build. Дождаться healthy у PostgreSQL и running у бота.",
        "В Telegram: /start, затем отправить короткий mp3 (рекомендуется 3–5 минут речи). Дождаться ответа.",
        "Проверить: есть транскрипт и аудит по критериям из prompt.md. При сбоях: docker compose logs -f bot — "
        "искать причину (сеть, ключи, формат API, таймауты Telegram).",
    ]:
        p = doc.add_paragraph(style="List Number")
        p.add_run(line)

    add_heading(doc, "8. Скриншот и комментарий для проверки", 1)
    add_para(
        doc,
        "Скриншот: приложите к этому PDF или вставьте скриншот успешного ответа бота в Telegram "
        "(окно чата с текстом аудита). В сгенерированном файле место под изображение не вставляется автоматически — "
        "при необходимости откройте DOCX в Word, вставьте скриншот в раздел ниже и снова экспортируйте в PDF.",
    )
    add_heading(doc, "Комментарий к сдаче (2–4 предложения)", 2)
    add_para(
        doc,
        "Сразу заработали: клонирование проекта, заполнение .env, docker compose up --build, поднятие Postgres и бота, "
        "команда /start и приём mp3 в Telegram.",
    )
    add_para(
        doc,
        "Трудности: при первом прогоне AssemblyAI вернул 400 на создание транскрипта из‑за устаревшего поля "
        "speech_model; после замены на speech_models запрос прошёл. Второй сбой выглядел как «проверьте ключи», "
        "но в логах OpenAI был 200 — проблема оказалась в таймауте Telegram при отправке длинного сообщения; "
        "помогли увеличенные таймауты клиента и повторные попытки отправки чанков.",
    )
    add_para(
        doc,
        "Итог: бот возвращает транскрипцию и аудит по заданным в prompt.md критериям.",
    )

    add_heading(doc, "Приложение. Файл prompt.md", 1)
    monospace_block(doc, prompt_text)

    doc.save(docx_path)


def try_pdf(docx_path: Path, pdf_path: Path) -> bool:
    try:
        from docx2pdf import convert

        convert(str(docx_path), str(pdf_path))
        return pdf_path.is_file()
    except Exception as exc:
        print(f"PDF: пропуск ({exc})", file=sys.stderr)
        return False


def main() -> int:
    project_root = Path(__file__).resolve().parent
    out_dir = project_root / "homework_pecb10"
    out_dir.mkdir(parents=True, exist_ok=True)

    prompt_path = project_root / "prompt.md"
    docx_path = out_dir / "PEcb10_domashnee_zadanie.docx"
    pdf_path = out_dir / "PEcb10_domashnee_zadanie.pdf"

    if not prompt_path.is_file():
        print(f"Не найден {prompt_path}", file=sys.stderr)
        return 1

    build_docx(docx_path, prompt_path.read_text(encoding="utf-8"))
    print(f"DOCX: {docx_path}")

    if try_pdf(docx_path, pdf_path):
        print(f"PDF:  {pdf_path}")
    else:
        print(
            "Не удалось создать PDF (обычно нужен Microsoft Word и docx2pdf). "
            "Откройте DOCX в Word и сохраните как PDF вручную.",
            file=sys.stderr,
        )
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
