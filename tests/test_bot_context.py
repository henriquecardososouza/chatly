import re
import time
from datetime import datetime

import pytest

from bot import artifacts
from bot.context import Transcript, build_context, escape_markdown
from common import protocol
from common.protocol import MsgType


def line(sender, text, ts, id=None):
    return protocol.Message(MsgType.MSG, sender, text, ts=ts, id=id)


def stamp(ts):
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M")


# ---- transcript ---------------------------------------------------------------------------


def test_transcript_keeps_messages_ordered_by_time_even_when_replayed_late():
    transcript = Transcript()
    transcript.add(line("bob", "live", 300.0, "c"))
    transcript.add(line("alice", "old replayed", 100.0, "a"))
    transcript.add(line("alice", "middle replayed", 200.0, "b"))
    assert [item.text for item in transcript.lines()] == ["old replayed", "middle replayed", "live"]


def test_transcript_ignores_duplicates_blank_and_non_chat_messages():
    transcript = Transcript()
    transcript.add(line("alice", "oi", 1.0, "m1"))
    transcript.add(line("alice", "oi", 1.0, "m1"))  # live message that the replay repeats
    transcript.add(line("alice", "   ", 2.0, "m2"))
    transcript.add(protocol.Message(MsgType.DM, "alice", "privado", ts=3.0, id="m3"))
    assert [item.text for item in transcript.lines()] == ["oi"]


def test_shared_files_appear_in_the_transcript_as_a_note():
    transcript = Transcript()
    files = [{"id": "f1", "name": "ata.pdf", "size": 10, "mime": "application/pdf"}]
    transcript.add(protocol.Message(MsgType.MSG, "alice", "segue a ata", ts=1.0, id="a", files=files))
    transcript.add(protocol.Message(MsgType.MSG, "bob", "", ts=2.0, id="b", files=files))  # file, no text
    assert [item.text for item in transcript.lines()] == ["segue a ata [anexo: ata.pdf]", "[anexo: ata.pdf]"]


def test_transcript_is_bounded():
    transcript = Transcript(max_lines=3)
    for i in range(5):
        transcript.add(line("alice", f"m{i}", float(i), f"id{i}"))
    assert [item.text for item in transcript.lines()] == ["m2", "m3", "m4"]


def test_render_labels_every_line_with_date_time_and_sender():
    transcript = Transcript()
    ts = time.mktime((2026, 11, 6, 14, 3, 0, 0, 0, -1))
    transcript.add(line("alice", "bom dia", ts, "1"))
    transcript.add(line("server", "bob entrou no chat", ts + 60, "2"))
    rendered = transcript.render(10_000).splitlines()
    assert rendered == ["[06/11/2026 14:03] alice: bom dia", "[06/11/2026 14:04] (sistema) bob entrou no chat"]


def test_render_drops_the_oldest_lines_first_when_over_budget():
    transcript = Transcript()
    for i in range(10):
        transcript.add(line("alice", f"mensagem {i:02d}", float(i), f"id{i}"))
    rendered = transcript.render(max_chars=120)
    assert "mensagem 09" in rendered and "mensagem 00" not in rendered
    assert "omitidas" in rendered.splitlines()[0]


def test_render_always_keeps_the_newest_line_even_when_it_alone_exceeds_the_budget():
    transcript = Transcript()
    transcript.add(line("alice", "x" * 500, 1.0, "1"))
    assert "x" * 500 in transcript.render(max_chars=10)


def test_markdown_is_literal_escaped_and_complete():
    transcript = Transcript()
    ts = time.mktime((2026, 11, 6, 9, 5, 0, 0, 0, -1))
    transcript.add(line("alice", "use **negrito** em pt-BR\n# não é título\nsegunda linha", ts, "1"))
    markdown = transcript.markdown()
    assert markdown.startswith("**[06/11/2026 09:05] alice:**")
    assert r"\*\*negrito\*\*" in markdown and "pt-BR" in markdown  # mid-line hyphens stay readable
    assert "  \n\\# não é título  \nsegunda linha" in markdown  # a line-leading '#' would be a heading


def test_empty_transcript_markdown_is_a_notice_not_an_empty_string():
    assert "nenhuma mensagem" in Transcript().markdown()


def test_escape_markdown():
    assert escape_markdown("a_b *c* [d](e)") == r"a\_b \*c\* \[d\](e)"
    assert escape_markdown("- item\n1. um\n  > citação\ntexto - normal 2. ok") == "\\- item\n1\\. um\n  \\> citação\ntexto - normal 2. ok"


# ---- prompt context -----------------------------------------------------------------------


def test_context_has_the_time_the_asker_the_people_and_the_chat():
    transcript = Transcript()
    transcript.add(line("alice", "vamos fechar o relatório", time.time(), "1"))
    now = datetime(2026, 11, 6, 15, 10)  # a Friday
    context = build_context(transcript, "alice", [("alice", "human"), ("bob", "human"), ("bot", "bot")], 10_000, now)
    assert "sexta-feira, 06/11/2026 15:10" in context
    assert "conversando com: alice" in context
    assert "alice, bob" in context and "bot," not in context
    assert "alice: vamos fechar o relatório" in context
    assert "não o mencione por iniciativa própria" in context


def test_context_for_an_empty_chat_says_so():
    assert "Ainda não há mensagens públicas" in build_context(Transcript(), "alice", [], 1000)


# ---- artifacts ----------------------------------------------------------------------------


def test_extract_pulls_files_out_of_the_visible_text():
    answer = 'Pronto, segue.\n<arquivo nome="ata.pdf">\n# Ata\n\ntexto\n</arquivo>\nBoa reunião!'
    visible, files = artifacts.extract(answer)
    assert visible == "Pronto, segue.\n\nBoa reunião!"
    assert files == [("ata.pdf", "# Ata\n\ntexto")]


def test_extract_handles_several_files_curly_quotes_case_and_an_unclosed_block():
    answer = '<ARQUIVO nome="a.md">um</ARQUIVO> e <arquivo nome=“b.txt”>dois</arquivo>\n<arquivo nome="c.md">cortado'
    visible, files = artifacts.extract(answer)
    assert files == [("a.md", "um"), ("b.txt", "dois"), ("c.md", "cortado")]
    assert visible == "e"


def test_extract_strips_code_fences_around_the_file_and_empty_fences_left_behind():
    answer = 'Veja:\n```xml\n<arquivo nome="x.md">\n```markdown\n# Titulo\n```\n</arquivo>\n```'
    visible, files = artifacts.extract(answer)
    assert files == [("x.md", "# Titulo")]
    assert visible == "Veja:"


def test_answers_without_files_are_untouched():
    assert artifacts.extract("só texto") == ("só texto", [])


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("ata.pdf", "ata.pdf"),
        ("ata", "ata.md"),
        ("../../Windows/virus.exe", "virus.exe.txt"),
        ("run.bat", "run.bat.txt"),
        ("RELATÓRIO.PDF", "RELATÓRIO.PDF"),
    ],
)
def test_file_names_are_sanitised_and_only_document_types_are_allowed(raw, expected):
    assert artifacts.normalise_name(raw) == expected


def test_text_files_are_written_verbatim_and_the_placeholder_is_expanded():
    files, problems = artifacts.build_files(
        [("ata.md", "# Ata\n\n{{conversa}}\n\nFim")], lambda: "**[x] alice:** oi"
    )
    assert problems == []
    assert files[0].name == "ata.md" and files[0].mime == "text/markdown"
    assert files[0].data.decode() == "# Ata\n\n**[x] alice:** oi\n\nFim"


def test_the_transcript_is_only_built_when_a_file_asks_for_it():
    calls = []
    artifacts.build_files([("a.md", "sem placeholder")], lambda: calls.append(1) or "x")
    assert calls == []


def test_duplicate_names_are_made_unique_and_the_count_is_limited():
    files, problems = artifacts.build_files([("a.md", "1"), ("a.md", "2")], lambda: "")
    assert [f.name for f in files] == ["a.md", "a (2).md"]
    many, problems = artifacts.build_files([(f"f{i}.md", "x") for i in range(7)], lambda: "")
    assert len(many) == 5 and "demais" in problems[0]


def test_a_failing_file_is_reported_without_losing_the_others(monkeypatch):
    def broken(text, title=None):
        raise RuntimeError("fonte ausente")

    monkeypatch.setattr(artifacts, "render_pdf", broken)
    files, problems = artifacts.build_files([("ruim.pdf", "# x"), ("bom.md", "ok")], lambda: "")
    assert [f.name for f in files] == ["bom.md"]
    assert problems == ["Não consegui gerar 'ruim.pdf': fonte ausente"]


MARKDOWN = """# Ata — Reunião “final”

- item **um** com acentuação: ação, coração, não
  - subitem

| Item | Dono |
|------|------|
| Relatório | alice |

```python
print("olá")
```
"""


def test_pdf_is_a_real_multi_feature_document():
    pdf = artifacts.render_pdf(MARKDOWN, title="Ata")
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF") and len(pdf) > 2000


def test_pdf_survives_emoji_and_very_long_documents():
    pdf = artifacts.render_pdf("😀 emoji e texto\n\n" + "linha de texto repetida. " * 4000)
    assert pdf.startswith(b"%PDF-")
    assert len(re.findall(rb"/Type\s*/Page(?!s)", pdf)) >= 5  # the text really spans several pages


def test_pdf_falls_back_to_builtin_fonts_without_system_fonts(monkeypatch):
    monkeypatch.setattr(artifacts, "_FONT_SETS", [])
    pdf = artifacts.render_pdf(MARKDOWN)  # curly quotes and em dash are not Latin-1: must not crash
    assert pdf.startswith(b"%PDF-")
