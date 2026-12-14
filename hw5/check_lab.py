#!/usr/bin/env python3
"""Verification for the MinIO version shipped with the assignment."""
from collections import Counter
import json
from urllib.request import Request, urlopen

from botocore.exceptions import ClientError

import check


def check_lifecycle(s3):
    print('\n=== 6. Lifecycle ===')
    rules = {
        rule['ID']: rule for rule in
        s3.get_bucket_lifecycle_configuration(Bucket=check.BUCKET)['Rules']
    }
    expire = rules.get('ExpireOldVersions', {})
    transition = rules.get('TransitionConverted', {})
    expiry_ok = (
        expire.get('Status') == 'Enabled'
        and expire.get('Filter', {}).get('Prefix') == 'docs/'
        and expire.get('NoncurrentVersionExpiration', {}).get('NoncurrentDays') == 7
    )
    (check.ok if expiry_ok else check.bad)('ExpireOldVersions: docs/, 7 дней')
    transition_ok = (
        transition.get('Status') == 'Enabled'
        and {'Days': 1, 'StorageClass': 'COLD'} in transition.get('Transitions', [])
        and {'Key': 'type', 'Value': 'converted'} in
        transition.get('Filter', {}).get('And', {}).get('Tags', [])
    )
    (check.ok if transition_ok else check.bad)('TransitionConverted: type=converted → COLD, 1 день')
    found = 'COLD' in check.mc('ilm', 'tier', 'ls', 'local')
    (check.ok if found else check.bad)('Уровень хранения COLD зарегистрирован')


def check_select(s3):
    print('\n=== 9. Analytics + S3 Select ===')
    request = Request(f'{check.REST_API}/api/v1/analytics/rebuild', method='POST',
                      headers={'X-API-Key': 'user-12345'})
    with urlopen(request, timeout=30) as response:
        key = json.load(response)['key']
        check.ok(f'POST /api/v1/analytics/rebuild → {response.status}')
    print(f'  CSV: {key}')

    queries = (
        'SELECT owner, COUNT(*) AS total_files FROM S3Object GROUP BY owner',
        'SELECT type, SUM(CAST(size_bytes AS INT)) AS total_size FROM S3Object GROUP BY type',
    )
    for query in queries:
        try:
            rows = check._sel(s3, key, query)
        except ClientError as error:
            detail = error.response['Error']
            if detail['Code'] != 'ParseSelectFailure' or 'GROUP' not in detail['Message']:
                raise
            print(f'  Ограничение MinIO: {detail["Message"]} ({query})')
        else:
            print(f'  {query}: {rows}')

    rows = check._sel(s3, key, 'SELECT owner, type, size_bytes FROM S3Object')
    if not rows:
        check.bad('S3 Select вернул пустой отчёт')
        return
    check.ok(f'S3 Select прочитал {len(rows)} строк CSV')
    counts = Counter()
    sizes = Counter()
    for row in rows:
        counts[row.get('owner') or '(без владельца)'] += 1
        sizes[row.get('type') or '(без тега)'] += int(row['size_bytes'])
    check.ok(f'Количество файлов по владельцам (Python): {dict(sorted(counts.items()))}')
    check.ok(f'Размеры по типам, байт (Python): {dict(sorted(sizes.items()))}')


def check_versioning(s3):
    # This fixture is recreated or restored by the stock versioning scenario.
    key = 'docs/user-12345/originals/contract.pdf'
    if check.exists(s3, key):
        s3.delete_object(Bucket=check.BUCKET, Key=key)
    check.check_versioning(s3)


def main():
    # Restore the demo object before scenarios that need to read it.
    scenarios = {'versioning': check_versioning, **{
        name: fn for name, fn in check.SCENARIOS.items() if name != 'versioning'
    }}
    scenarios.update(lifecycle=check_lifecycle, select=check_select)
    check.SCENARIOS = scenarios
    check.main()


if __name__ == '__main__':
    main()
