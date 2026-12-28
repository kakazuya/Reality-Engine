"""Prepare an offline HP candidate. No changes to the original modules or stores."""
from datetime import date
import hashlib
import json
from pathlib import Path
import zlib


def checked(name, sha):
    raw = Path(name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError(f'Unexpected input {name}')
    return raw


def emit(name, data):
    path = Path(name)
    if path.exists() and path.read_bytes() == data:
        return
    with path.open('xb') as f:
        f.write(data)


def prepare():
    raw = checked('identity.z', '0dc5100897af75502b0c46731f59708e04c766897f79e27f9298a25ad1bdb74f')
    rows, names, master, history = json.loads(zlib.decompress(raw))
    # Add point observations only. Never infer validity before or after the listing.
    for record in json.loads(Path('listings16.json').read_bytes()):
        day = date.fromisoformat(record['listed']).isoformat()
        code, isin = record['code'], record['isin']
        owners = {sid for sid, kind, val, start, end, _ in names
                  if kind == 'bse_code' and val == code and start and start <= day <= (end or day)}
        if len(owners) != 1:
            raise ValueError(f'No unique dated security for {code}')
        sid = owners.pop()
        if not any(r[0] == sid and r[1] == code and r[3][:7] == isin[:7] for r in rows):
            raise ValueError(f'Issuer mismatch for {code}')
        if any(k == 'isin' and v == isin and other != sid for other, k, v, *_ in names):
            raise ValueError(f'Conflicting ISIN {isin}')
        if any(i == isin and c != code for i, _, c, _ in master):
            raise ValueError(f'Conflicting master {isin}')
        for kind in ('name', 'isin'):
            names.append([sid, kind, record[kind], day, day, record['source']])
    directory = checked('directory14.py', '47227c744c4bdb3d0493b2f567235819d58e8bdcb8e1e16f57ca1cfd731136a1')
    notice = checked('notice14.py', '46e1e457c80f0a34cef096c57f8f5a1b693e4aa3ab36c3fa6c64ab1443b468c1')
    emit('identity16.z', zlib.compress(json.dumps([rows, names, master, history]).encode(), 9))
    emit('directory16.py', directory.replace(b'identity.z', b'identity16.z'))
    emit('notice16.py', notice.replace(b'from directory14 import', b'from directory16 import'))
    test = Path('test_notice14.py').read_bytes()
    emit('test_notice16.py', test.replace(b'import notice14 as n', b'import notice16 as n'))
    audit = Path('audit.py').read_text()
    emit('audit16.py', audit.replace('audit.json', 'audit16.json').encode())
    emit('fresh16.py', audit.replace("allrows=list(records())",
         "truth.update(json.loads(Path('truth16.json').read_text()))\nallrows=list(records())"
         ).replace('audit.json', 'fresh16.json').encode())


if __name__ == '__main__':
    prepare()
