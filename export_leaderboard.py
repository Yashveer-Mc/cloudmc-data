#!/usr/bin/env python3
"""
CloudMC leaderboard exporter.

Reads your Minecraft server's own files over SFTP (Pterodactyl panels support this)
and writes leaderboard.json for the website:

  playtime   <- world/stats/<uuid>.json   (play time, in seconds)
  kills      <- world/stats/<uuid>.json   (player kills, or all kills)
  economytop <- plugins/Essentials/userdata/<uuid>.yml   (EssentialsX money)

Settings come from environment variables (GitHub Secrets / Variables):
  SFTP_HOST, SFTP_PORT (default 2022), SFTP_USER, SFTP_PASS
  WORLD_DIR      main world folder name          (default: world)
  KILLS_MODE     "players" or "all"              (default: players)
  EXCLUDE_NAMES  comma separated names to hide   (default: none)

Test on your own PC against a copy of the server folder:
  python export_leaderboard.py --local /path/to/server_folder
"""
import argparse, datetime, json, os, re, socket, sys, time

try: sys.stdout.reconfigure(line_buffering=True)
except Exception: pass

OUTPUT = 'leaderboard.json'
TOP_N = 25
WORLD_DIR = (os.environ.get('WORLD_DIR') or 'world').strip().strip('/')
KILLS_MODE = (os.environ.get('KILLS_MODE') or 'players').strip().lower()
EXCLUDE = {n.strip().lower() for n in (os.environ.get('EXCLUDE_NAMES') or '').split(',') if n.strip()}
ESSENTIALS_DIR = 'plugins/Essentials/userdata'


class LocalFS:
    def __init__(self, root): self.root = root
    def listdir(self, path):
        try: return os.listdir(os.path.join(self.root, path))
        except OSError: return []
    def read(self, path):
        try:
            with open(os.path.join(self.root, path), 'rb') as f: return f.read()
        except OSError: return None
    def close(self): pass


class SftpFS:
    def __init__(self):
        import paramiko
        host = (os.environ.get('SFTP_HOST') or '').strip()
        user = (os.environ.get('SFTP_USER') or '').strip()
        pw = os.environ.get('SFTP_PASS') or ''
        port = int(os.environ.get('SFTP_PORT') or 2022)
        if not (host and user and pw):
            sys.exit('Missing SFTP_HOST / SFTP_USER / SFTP_PASS settings.')
        print('Connecting to', host + ':' + str(port), 'as', user, '...')
        try:
            sock = socket.create_connection((host, port), timeout=20)
        except OSError as ex:
            sys.exit('CONNECTION FAILED: could not reach ' + host + ':' + str(port) +
                     ' (' + str(ex) + '). The host may be blocking GitHub, or the address/port is wrong.')
        try:
            self.t = paramiko.Transport(sock)
            self.t.banner_timeout = 20
            self.t.auth_timeout = 20
            self.t.connect(username=user, password=pw)
        except paramiko.AuthenticationException:
            sys.exit('LOGIN FAILED: wrong SFTP username or password.')
        except Exception as ex:
            sys.exit('SFTP handshake failed: ' + str(ex))
        self.sftp = paramiko.SFTPClient.from_transport(self.t)
        self.sftp.get_channel().settimeout(30)
        print('Connected.')
    def listdir(self, path):
        try: return self.sftp.listdir(path)
        except IOError: return []
    def read(self, path):
        try:
            with self.sftp.open(path, 'rb') as f:
                f.prefetch()
                return f.read()
        except IOError: return None
    def close(self):
        try: self.sftp.close(); self.t.close()
        except Exception: pass


def load_names(fs):
    names = {}
    raw = fs.read('usercache.json')
    if raw:
        try:
            for e in json.loads(raw.decode('utf-8')):
                if e.get('uuid') and e.get('name'): names[e['uuid'].lower()] = e['name']
        except Exception as ex:
            print('Could not read usercache.json:', ex)
    return names


def parse_essentials(text):
    money = name = None
    m = re.search(r"^money:\s*['\"]?([-+0-9.,eE]+)['\"]?\s*$", text, re.M)
    if m:
        try: money = float(m.group(1).replace(',', ''))
        except ValueError: pass
    n = re.search(r"^last-account-name:\s*['\"]?(.+?)['\"]?\s*$", text, re.M)
    if n: name = n.group(1)
    return money, name


def top(entries):
    entries = [e for e in entries if e['value'] > 0 and e['name'].lower() not in EXCLUDE]
    entries.sort(key=lambda e: e['value'], reverse=True)
    return entries[:TOP_N]


def build(fs):
    names = load_names(fs)
    playtime, kills, economy = [], [], []
    skipped = 0

    # EssentialsX money (also gives us player names for people missing from usercache.json)
    eco = {}
    eco_files = [f for f in fs.listdir(ESSENTIALS_DIR) if f.endswith('.yml')]
    print('EssentialsX files found:', len(eco_files))
    for i, f in enumerate(eco_files):
        if i and i % 50 == 0: print('  money files read:', i, '/', len(eco_files))
        uuid = f[:-4].lower()
        raw = fs.read(ESSENTIALS_DIR + '/' + f)
        if not raw: continue
        money, ename = parse_essentials(raw.decode('utf-8', 'ignore'))
        eco[uuid] = (money, ename)
        if ename and uuid not in names: names[uuid] = ename
    for uuid, (money, _) in eco.items():
        name = names.get(uuid)
        if money is not None and name:
            economy.append({'name': name, 'value': round(money, 2)})

    stat_files = [f for f in fs.listdir(WORLD_DIR + '/stats') if f.endswith('.json')]
    print('Stat files found:', len(stat_files))
    for i, f in enumerate(stat_files):
        if i and i % 50 == 0: print('  stat files read:', i, '/', len(stat_files))
        uuid = f[:-5].lower()
        raw = fs.read(WORLD_DIR + '/stats/' + f)
        if not raw: continue
        try: stats = json.loads(raw.decode('utf-8')).get('stats', {})
        except Exception: continue
        name = names.get(uuid)
        if not name:
            skipped += 1
            continue
        custom = stats.get('minecraft:custom', {})
        ticks = max(custom.get('minecraft:play_time', 0), custom.get('minecraft:play_one_minute', 0))
        pk = custom.get('minecraft:player_kills', 0)
        mk = custom.get('minecraft:mob_kills', 0)
        playtime.append({'name': name, 'value': int(ticks // 20)})
        kills.append({'name': name, 'value': int(pk + mk if KILLS_MODE == 'all' else pk)})

    if skipped:
        print('Skipped', skipped, 'players with no known name.')
    if not stat_files and not eco_files:
        sys.exit('No player data found. Check WORLD_DIR and the SFTP login.')

    return {
        'updated': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'economytop': top(economy),
        'playtime': top(playtime),
        'kills': top(kills),
    }


def stable(d):
    return json.dumps({k: v for k, v in d.items() if k != 'updated'}, sort_keys=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--local', help='read from a local copy of the server folder instead of SFTP')
    args = ap.parse_args()
    fs = LocalFS(args.local) if args.local else SftpFS()
    try:
        data = build(fs)
    finally:
        fs.close()
    if os.path.exists(OUTPUT):
        try:
            with open(OUTPUT, encoding='utf-8') as f:
                if stable(json.load(f)) == stable(data):
                    print('No changes. Leaving', OUTPUT, 'as it is.')
                    return
        except Exception: pass
    with open(OUTPUT, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print('Wrote', OUTPUT, '->', {k: len(v) for k, v in data.items() if isinstance(v, list)})


if __name__ == '__main__':
    main()
