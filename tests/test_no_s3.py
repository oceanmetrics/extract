"""no executed code names the retired S3 bucket: the package, the CI workflow and the project file are scanned line by
line. the only lines that may are the two rewrite-source constants of om_extract/storage.py (ALLOW below, each with its
reason). tests, fixtures, the README and the changelog are not executed and are not scanned."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# assembled from parts, so the rule is not typed as one literal anywhere but in om_extract/storage.py
_AWS = "amazon" + "aws"
_BUCKET = "oceanmetrics.io" + "-public"
S3_RE = re.compile(rf"s3[.-](?:[a-z0-9-]+\.)?{_AWS}\.com|\bs3://|{re.escape(_BUCKET)}", re.I)

#: (path, the line's start) -> why the line may name S3. a line is allowed only when it starts exactly so
ALLOW = {
  ("om_extract/storage.py", "S3_PATH_STYLE = "):
    "the path-style address older published hrefs carry: a `from_` host of rewrite_storage_urls(), never read",
  ("om_extract/storage.py", "S3_VIRTUAL_HOST = "):
    "the virtual-hosted address older published hrefs carry: a `from_` host of rewrite_storage_urls(), never read",
}


def executed_files(root: Path = ROOT) -> list[Path]:
  """the files that run: the package (python, sql, js), the workflows and the project file"""
  files = [p for p in (root / "om_extract").rglob("*") if p.is_file() and p.suffix in {".py", ".sql", ".js", ".json", ".sh"}]
  files += sorted((root / ".github").rglob("*.y*ml")) + [root / "pyproject.toml"]
  return sorted(p for p in files if "__pycache__" not in p.parts)


def find_s3(root: Path, files: list[Path], allow: dict = ALLOW) -> list[str]:
  """`path:line: text` of every line that names S3 and is not allowed"""
  hits = []
  for p in files:
    rel = p.relative_to(root).as_posix()
    for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
      if S3_RE.search(line) and not any(rel == f and line.startswith(start) for f, start in allow):
        hits.append(f"{rel}:{i}: {line.strip()[:120]}")
  return hits


def test_the_pattern_matches_every_form_of_the_bucket_address():
  host = f"s3.us-east-1.{_AWS}.com"
  for s in (f"https://{host}/{_BUCKET}/a.json", f"https://{_BUCKET}.s3.{_AWS}.com/a", f"https://s3.{_AWS}.com/b/a",
            f"https://s3-us-west-2.{_AWS}.com/b/a", "s3" + "://any-bucket/key", f"aws s3 ls {_BUCKET}"):
    assert S3_RE.search(s), s
  for s in ("https://storage.oceanmetrics.io/indicators/indicators.json", "oceanmetrics-io-public-enam",
            "https://aws.amazon.com/", "css3://x", "the s3 store"):
    assert not S3_RE.search(s), s


def test_the_scan_finds_a_reader_and_honours_only_an_exact_allowed_line(tmp_path):
  (tmp_path / "om_extract").mkdir()
  f = tmp_path / "om_extract" / "storage.py"
  f.write_text(f'S3_PATH_STYLE = "https://s3.us-east-1.{_AWS}.com/{_BUCKET}"\n'
               f'BASE = "https://s3.us-east-1.{_AWS}.com/{_BUCKET}"\n'
               'OK = "https://storage.oceanmetrics.io"\n')
  assert find_s3(tmp_path, [f]) == [f'om_extract/storage.py:2: BASE = "https://s3.us-east-1.{_AWS}.com/{_BUCKET}"']
  assert len(find_s3(tmp_path, [f], allow={})) == 2
  g = tmp_path / "om_extract" / "reader.py"
  g.write_text(f'S3_PATH_STYLE = "https://s3.us-east-1.{_AWS}.com/{_BUCKET}"\n')  # the same line in another file
  assert find_s3(tmp_path, [g]) == [f'om_extract/reader.py:1: S3_PATH_STYLE = "https://s3.us-east-1.{_AWS}.com/{_BUCKET}"']


def test_no_executed_code_names_the_s3_host_or_bucket():
  files = executed_files()
  assert ROOT / "om_extract" / "storage.py" in files and ROOT / ".github" / "workflows" / "ci.yml" in files
  assert find_s3(ROOT, files) == []


def test_the_allow_list_is_two_reasoned_lines_that_still_exist():
  assert len(ALLOW) == 2 and all(len(why) > 20 for why in ALLOW.values())
  lines = (ROOT / "om_extract" / "storage.py").read_text().splitlines()
  for f, start in ALLOW:
    assert sum(line.startswith(start) for line in lines) == 1, f"{f}: {start!r} is gone: drop it from ALLOW"
