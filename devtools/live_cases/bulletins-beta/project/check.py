from pathlib import Path
lines = Path('index.txt').read_text().splitlines()
assert lines == sorted(Path('source.txt').read_text().splitlines())
