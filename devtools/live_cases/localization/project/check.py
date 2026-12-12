from pathlib import Path

lines = Path('notices.md').read_text().splitlines()
keys = ['Airport', 'Bus', 'Coach', 'Dock', 'Express', 'Ferry', 'Garage', 'Hotel', 'Intercity', 'Jetty', 'Kayak', 'Archive']
failed = [k for i, k in enumerate(keys) if len(lines) != len(keys)
          or lines[i] != '- **{key}** {mode}'.format(key=k, mode='Present documentation upon arrival.' if k == 'Archive' else 'Show your papers when you arrive.')]
print('GOAL_CASES all=' + ','.join(keys) + ' failed=' + (','.join(failed) or '-'))
raise SystemExit(bool(failed))
