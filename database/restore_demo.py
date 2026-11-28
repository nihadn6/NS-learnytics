"""Restore the synthetic institute snapshot to a NEW database, preserving live credentials.

Run from the repository: python database/restore_demo.py --database ns_learnytics_demo
Uses the app's DB_HOST, DB_PORT, DB_USER, DB_PASS and DB_SSL_REQUIRED environment variables.
The target database must not already exist. This command never overwrites a database.
"""
import argparse
import concurrent.futures
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import uuid
import zipfile

import pymysql
from werkzeug.security import generate_password_hash


def load_snapshot(folder):
    manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['synthetic'] is True, 'This command accepts only the synthetic demo.'
    for name, expected in manifest['sha256'].items():
        assert Path(name).name == name, 'Invalid manifest path'
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == expected, name
    data = json.loads(gzip.decompress((folder / 'snapshot.json.gz').read_bytes()))
    assert data['format_version'] == 1 and data['synthetic'] is True
    for table, content in data['tables'].items():
        assert re.fullmatch(r'[A-Za-z0-9_]+', table), 'Invalid table name'
        assert len(content['rows']) == manifest['counts'][table], table
    return data, manifest


def restore(database, credentials_path=None):
    assert re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', database), 'Invalid database name'
    root = Path(__file__).resolve().parents[1]
    folder = root / 'database' / 'demo_data'
    data, manifest = load_snapshot(folder)
    uploads = root / 'static' / 'uploads' / 'lms'
    credentials_path = Path(credentials_path) if credentials_path else root / 'scratch' / f'{database}_logins.csv'
    assert not credentials_path.exists(), 'Choose a new credentials file; existing files are never overwritten.'
    ssl_config = None
    if os.environ.get('DB_SSL_REQUIRED', 'false').lower() == 'true':
        ca = Path('/etc/ssl/certs/ca-certificates.crt')
        ssl_config = {'ca': str(ca)} if ca.exists() else {}
    conn = pymysql.connect(host=os.getenv('DB_HOST', '127.0.0.1'),
                           port=int(os.getenv('DB_PORT', '3306')),
                           user=os.getenv('DB_USER', 'root'), password=os.getenv('DB_PASS', ''),
                           charset='utf8', ssl=ssl_config,
                           cursorclass=pymysql.cursors.DictCursor, autocommit=False)
    created_database = False
    committed = False
    created_files = []
    credentials_created = False
    try:
        with conn.cursor() as cursor:
            cursor.execute('SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s', (database,))
            assert cursor.fetchone() is None, 'Target database already exists. Choose a new database name.'
            # Validate every archive member before touching the database or filesystem.
            with zipfile.ZipFile(folder / 'learning_files.zip') as archive:
                members = archive.infolist()
                assert len(members) == manifest['learning_files']
                for member in members:
                    assert member.filename == Path(member.filename).name and member.filename.startswith('demo2026_')
                    path = uploads / member.filename
                    if path.exists():
                        assert path.read_bytes() == archive.read(member), 'Existing upload differs: ' + member.filename
            users = data['tables']['users']['rows']
            def credential(user):
                password = 'Demo!' + secrets.token_urlsafe(12)
                return user['id'], password, generate_password_hash(password, method='pbkdf2:sha256:260000')
            print(f'Generating fresh credentials for {len(users)} demo accounts...', flush=True)
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                generated = {uid: (password, hashed) for uid, password, hashed in pool.map(credential, users)}
            credentials_path.parent.mkdir(parents=True, exist_ok=True)
            with credentials_path.open('x', encoding='utf-8', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(['role', 'name', 'email', 'temporary_password'])
                for user in users:
                    password, hashed = generated[user['id']]
                    writer.writerow([user['role'], user['name'], user['email'], password])
                    user['password_hash'] = hashed
            credentials_created = True
            for profile in data['tables']['student_profiles']['rows']:
                profile['qr_code'] = uuid.uuid4().hex
            cursor.execute(f'CREATE DATABASE `{database}` CHARACTER SET utf8')
            created_database = True
            conn.select_db(database)
            cursor.execute('SET FOREIGN_KEY_CHECKS=0')
            for content in data['tables'].values():
                cursor.execute(content['create_sql'])
            for table, content in data['tables'].items():
                rows = content['rows']
                if not rows:
                    continue
                columns = list(rows[0])
                sql = f'INSERT INTO `{table}` ({",".join("`"+c+"`" for c in columns)}) VALUES ({",".join(["%s"]*len(columns))})'
                for offset in range(0, len(rows), 500):
                    cursor.executemany(sql, [tuple(row[c] for c in columns) for row in rows[offset:offset+500]])
            # Validate references explicitly: enabling FK checks doesn't validate earlier inserts.
            for table in data['tables']:
                cursor.execute('SELECT COLUMN_NAME,REFERENCED_TABLE_NAME,REFERENCED_COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND REFERENCED_TABLE_NAME IS NOT NULL', (database, table))
                for fk in cursor.fetchall():
                    col, parent, pk = fk['COLUMN_NAME'], fk['REFERENCED_TABLE_NAME'], fk['REFERENCED_COLUMN_NAME']
                    cursor.execute(f'SELECT COUNT(*) AS n FROM `{table}` t LEFT JOIN `{parent}` p ON t.`{col}`=p.`{pk}` WHERE t.`{col}` IS NOT NULL AND p.`{pk}` IS NULL')
                    assert cursor.fetchone()['n'] == 0, f'Broken relationship: {table}.{col}'
            for table, expected in manifest['counts'].items():
                cursor.execute(f'SELECT COUNT(*) AS n FROM `{table}`')
                assert cursor.fetchone()['n'] == expected, table
            uploads.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(folder / 'learning_files.zip') as archive:
                for member in archive.infolist():
                    path = uploads / member.filename
                    if not path.exists():
                        with path.open('xb') as output:
                            created_files.append(path)
                            output.write(archive.read(member))
            cursor.execute('SET FOREIGN_KEY_CHECKS=1')
            conn.commit()
            committed = True
        print(f'Restored {sum(manifest["counts"].values())} records to {database}.', flush=True)
        print(f'Fresh demo logins saved locally: {credentials_path}', flush=True)
        print(f'Set DB_NAME={database} before starting the app.', flush=True)
        return manifest
    except BaseException:
        if not committed:
            conn.rollback()
            if created_database:
                with conn.cursor() as cursor:
                    cursor.execute('SET FOREIGN_KEY_CHECKS=0')
                    cursor.execute(f'DROP DATABASE `{database}`')
            for path in created_files:
                path.unlink(missing_ok=True)
            if credentials_created:
                credentials_path.unlink(missing_ok=True)
        raise
    finally:
        conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, help='New demo database name; must not already exist')
    parser.add_argument('--credentials-file', help='Local CSV for newly generated passwords (default: ignored scratch folder)')
    arguments = parser.parse_args()
    restore(arguments.database, arguments.credentials_file)
