"""Properties of the shipped interface that hold without running it."""

import re
from pathlib import Path

FRONTEND = Path(__file__).parents[1] / "frontend"
OWN = sorted((FRONTEND / "js").glob("*.js"))


def test_untrusted_text_has_no_way_to_become_markup_or_code():
    for path in OWN:
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function", source), path.name


def test_everything_the_page_loads_is_in_the_repository():
    shipped = [FRONTEND / "index.html", FRONTEND / "css" / "aura.css", *OWN]
    loaded = re.compile(r"""(?:src|href)="(/[^"#]+)"|url\("([^"]+)"\)|(?:from|import) "([^"]+)\"""")
    found = 0
    for path in shipped:
        for match in loaded.finditer(path.read_text(encoding="utf-8")):
            target = next(group for group in match.groups() if group)
            file = FRONTEND / target.removeprefix("/static/") if target.startswith("/") else (path.parent / target).resolve()
            assert file.is_file(), f"{path.name} loads {target}, which is not shipped"
            found += 1
    assert found > 20


def test_every_class_in_use_is_styled_and_no_script_is_inline():
    index = (FRONTEND / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)|\son[a-z]+\s*=", index)
    styles = (FRONTEND / "css" / "aura.css").read_text(encoding="utf-8")
    styled = set(re.findall(r"\.([a-z][a-z-]*)", styles))
    used = set()
    for path in OWN:
        for value in re.findall(r'class="([a-z][a-z -]*)"', path.read_text(encoding="utf-8")):
            used.update(value.split())
    # Names that only locate an element.
    assert used - styled <= {"title-input", "what", "when", "day", "plan"}, sorted(used - styled)
