import sys
from pathlib import Path

expected = '''- **Airport** Show your papers when you arrive.
- **Bus** Show your papers when you arrive.
- **Coach** Show your papers when you arrive.
- **Dock** Show your papers when you arrive.
- **Express** Show your papers when you arrive.
- **Ferry** Show your papers when you arrive.
- **Garage** Show your papers when you arrive.
- **Hotel** Show your papers when you arrive.
- **Intercity** Show your papers when you arrive.
- **Jetty** Show your papers when you arrive.
- **Kayak** Show your papers when you arrive.
- **Archive** Present documentation upon arrival.
'''
assert (Path(sys.argv[1]) / 'notices.md').read_bytes() == expected.encode()
