#!/usr/bin/env python3
import cgi
import csv
import io
import json
import os
import re
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

BUCKET = 'docvault'
CONFIG = Config(signature_version='s3v4', s3={'addressing_style': 'path'})
def client(endpoint):
    return boto3.client('s3', endpoint_url=endpoint, aws_access_key_id='minioadmin', aws_secret_access_key='minioadmin', region_name='ru-central1', config=CONFIG)
s3 = client(os.getenv('S3_ENDPOINT', 'http://minio:9000'))
public_s3 = client(os.getenv('S3_PUBLIC_ENDPOINT', 'http://localhost:9000'))

class Handler(BaseHTTPRequestHandler):
    def respond(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        owner = self.headers.get('X-API-Key', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]+', owner):
            return self.respond(401, {'error': 'UNAUTHORIZED'})
        path = urlparse(self.path).path
        prefix = f'docs/{owner}/originals/'
        if path == '/api/v1/documents' and self.command == 'POST':
            if not self.headers.get('Content-Type', '').lower().startswith('multipart/form-data;'):
                return self.respond(415, {'error': 'UNSUPPORTED_FORMAT'})
            form = cgi.FieldStorage(fp=self.rfile, headers=self.headers, environ={'REQUEST_METHOD': 'POST', 'CONTENT_TYPE': self.headers['Content-Type']})
            if 'file' not in form or isinstance(form['file'], list):
                return self.respond(415, {'error': 'UNSUPPORTED_FORMAT'})
            file = form['file']
            filename = os.path.basename((file.filename or '').replace('\\', '/'))
            if file.type != 'application/pdf' or not filename.lower().endswith('.pdf'):
                return self.respond(415, {'error': 'UNSUPPORTED_FORMAT'})
            doc_id = str(uuid.uuid4())
            s3.put_object(Bucket=BUCKET, Key=prefix + doc_id + '.pdf', Body=file.file.read(), ContentType='application/pdf', Metadata={'owner': owner, 'filename': filename}, Tagging='type=original&visibility=private')
            return self.respond(201, {'doc_id': doc_id, 'filename': filename})
        if path == '/api/v1/documents' and self.command == 'GET':
            docs = []
            for page in s3.get_paginator('list_objects_v2').paginate(Bucket=BUCKET, Prefix=prefix):
                for obj in page.get('Contents', []):
                    if not obj['Key'].endswith('.pdf'): continue
                    info = s3.head_object(Bucket=BUCKET, Key=obj['Key'])
                    docs.append({'doc_id': obj['Key'][len(prefix):-4], 'filename': info.get('Metadata', {}).get('filename', ''), 'size': obj['Size'], 'uploaded_at': obj['LastModified'].isoformat()})
            return self.respond(200, {'documents': docs})
        match = re.fullmatch(r'/api/v1/documents/([A-Za-z0-9_-]+)/url', path)
        if match and self.command == 'GET':
            key = prefix + match.group(1) + '.pdf'
            try:
                info = s3.head_object(Bucket=BUCKET, Key=key)
            except ClientError as e:
                if e.response['Error']['Code'] in ('404', 'NoSuchKey', 'NotFound'):
                    return self.respond(404, {'error': 'NOT_FOUND'})
                raise
            if info.get('Metadata', {}).get('owner') != owner:
                return self.respond(403, {'error': 'FORBIDDEN'})
            url = public_s3.generate_presigned_url('get_object', Params={'Bucket': BUCKET, 'Key': key}, ExpiresIn=3600)
            return self.respond(200, {'url': url, 'expires_in': 3600})
        if path == '/api/v1/analytics/rebuild' and self.command == 'POST':
            report = io.StringIO(newline='')
            writer = csv.writer(report)
            writer.writerow(['owner', 'type', 'size_bytes'])
            for page in s3.get_paginator('list_objects_v2').paginate(Bucket=BUCKET):
                for obj in page.get('Contents', []):
                    key = obj['Key']
                    info = s3.head_object(Bucket=BUCKET, Key=key)
                    tags = {t['Key']: t['Value'] for t in s3.get_object_tagging(Bucket=BUCKET, Key=key)['TagSet']}
                    parts = key.split('/')
                    object_owner = info.get('Metadata', {}).get('owner') or (parts[1] if len(parts) > 2 and parts[0] == 'docs' else '')
                    writer.writerow([object_owner, tags.get('type', ''), info['ContentLength']])
            key = 'analytics/' + datetime.now(timezone.utc).strftime('%Y-%m-%d') + '/audit_report.csv'
            s3.put_object(Bucket=BUCKET, Key=key, Body=report.getvalue().encode(), ContentType='text/csv')
            return self.respond(200, {'status': 'ok', 'key': key})
        return self.respond(404, {'error': 'NOT_FOUND'})

    def dispatch(self):
        try:
            self.handle_request()
        except Exception as e:
            print(f'API error: {e}', flush=True)
            self.respond(500, {'error': 'INTERNAL_ERROR'})
    do_GET = dispatch
    do_POST = dispatch

if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', 8000), Handler).serve_forever()
