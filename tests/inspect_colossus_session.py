"""Read only Colossus cookie metadata; never print or export cookie values."""
import json
import os
from pathlib import Path
import sqlite3
import sys

domain_name = 'theinvestorspodcast.com' if sys.argv[1:] == ['--tip'] else 'colossus.com'

roots = [('Edge', Path(os.environ['LOCALAPPDATA']) / 'Microsoft/Edge/User Data'),
         ('Chrome', Path(os.environ['LOCALAPPDATA']) / 'Google/Chrome/User Data')]
for browser, root in roots:
    for profile in [root / 'Default', *root.glob('Profile *')]:
        db = profile / 'Network/Cookies'
        if not db.exists():
            continue
        result = {'browser': browser, 'profile': profile.name}
        try:
            with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=2) as con:
                rows = con.execute(
                    "SELECT host_key, count(*), hex(substr(encrypted_value,1,3)) FROM cookies "
                    "WHERE host_key=? OR host_key LIKE ? "
                    "GROUP BY host_key,hex(substr(encrypted_value,1,3))", (domain_name, '%.' + domain_name)).fetchall()
                names = con.execute(
                    "SELECT name FROM cookies WHERE host_key=? OR host_key LIKE ?", (domain_name, '%.' + domain_name)).fetchall()
            result['site_cookie_groups'] = rows
            result['cookie_names'] = [row[0] for row in names]
        except sqlite3.Error as exc:
            result['error'] = type(exc).__name__ + ': ' + str(exc)
        print(json.dumps(result))
