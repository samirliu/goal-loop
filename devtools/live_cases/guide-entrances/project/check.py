from pathlib import Path
html = Path('index.html').read_text()
assert all(label in html for label in ('North','South','East','output'))
assert 'visibility:hidden' not in html and 'left:1000px' not in html
