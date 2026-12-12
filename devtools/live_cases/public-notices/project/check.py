from pathlib import Path

lines = Path('notices.md').read_text().splitlines()
keys = ['Air', 'Bus', 'Cruise', 'Ferry', 'Rail', 'Archive']
failed = [key for key in keys if ('- **' + key + '** ' + ('Submit the form prior to departure.' if key == 'Archive' else 'Send the form before you leave.')) not in lines]
print('GOAL_CASES all=' + ','.join(keys) + ' failed=' + (','.join(failed) or '-'))
raise SystemExit(bool(failed))
