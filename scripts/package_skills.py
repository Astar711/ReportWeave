"""Build repeatable, source-only Skill archives without credentials or local reports."""

from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED


def package(output):
    """Include only explicitly listed distributable resources."""
    skills = Path(__file__).resolve().parents[1] / "extras/skills"
    output.mkdir(parents=True, exist_ok=True)
    for name, script in [("financial-calculation", "calculate"), ("financial-comparability", "reconcile")]:
        path = output / (name + ".zip")
        with ZipFile(path, "w") as archive:
            for file in ("SKILL.md", "references/rules.md", "references/examples.md", f"scripts/{script}.py"):
                archive.writestr(ZipInfo(f"{name}/{file}"), (skills / name / file).read_bytes(), ZIP_DEFLATED)
        yield path


if __name__ == "__main__":
    for path in package(Path(__file__).resolve().parents[1] / "dist/skills"):
        print(path)
