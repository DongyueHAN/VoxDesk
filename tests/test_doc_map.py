"""Check the README map and inline links in the maintained specifications."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def check_map(root):
    docs = root / "docs"
    pages = [docs / "tickets.md"]
    for folder in ("adr", "agents", "design", "spec"):
        pages.extend((docs / folder).glob("*.md"))
    readme = root / "README.md"
    navigation = readme.read_text(encoding="utf8").split("## 文档地图（阅读顺序）")[1].split("\n## ")[0]
    for page in pages:
        name = page.relative_to(root).as_posix()
        assert navigation.count(f"]({name})") == 1, f"README 文档地图应有唯一入口 {name}"
    ids = [p.name.split("-")[0] for p in pages if p.parent == docs / "adr"]
    assert len(ids) == len(set(ids)), "ADR 编号重复，请分配新编号"
    for page in [readme, *pages]:
        body = page.read_text(encoding="utf8")
        for link in re.findall(r"\]\(([^)]+)\)", body):
            if "://" in link or link.startswith("mailto:"):
                continue
            path, _, anchor = link.partition("#")
            target = (page.parent / path).resolve() if path else page
            assert target.is_relative_to(root) and target.exists(), f"{page.name} 链接失效 {link}"
            if anchor and target.suffix == ".md":
                headings = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf8"), re.M)
                slugs = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
                assert anchor in slugs, f"{page.name} 标题链接失效 {link}"


def test_document_map():
    check_map(ROOT)
