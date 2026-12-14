#!/usr/bin/env python3
"""Prepare the exercise data after helper reset; run inside the helper container."""
import json
import subprocess

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

BUCKET = 'docvault'
COLD_BUCKET = 'docvault-cold'
ENDPOINT = 'http://minio:9000'
COLD_ENDPOINT = 'http://minio-cold:9000'
CREDENTIAL = 'minioadmin'
REGION = 'ru-central1'
PREFIX = 'docs/user-12345/originals/'
PART_SIZE = 5 * 1024 * 1024
PART_COUNT = 10
WEBHOOK = 'arn:minio:sqs::primary:webhook'


def s3_client(endpoint):
    return boto3.client(
        's3', endpoint_url=endpoint, aws_access_key_id=CREDENTIAL,
        aws_secret_access_key=CREDENTIAL, region_name=REGION,
        config=Config(signature_version='s3v4'),
    )


def mc(*args):
    return subprocess.run(['mc', *args], check=True, capture_output=True, text=True).stdout


def configure_minio():
    cold = s3_client(COLD_ENDPOINT)
    try:
        cold.head_bucket(Bucket=COLD_BUCKET)
    except ClientError as error:
        if error.response['Error']['Code'] not in {'404', 'NoSuchBucket', 'NotFound'}:
            raise
        cold.create_bucket(Bucket=COLD_BUCKET, CreateBucketConfiguration={'LocationConstraint': REGION})

    mc('alias', 'set', 'local', ENDPOINT, CREDENTIAL, CREDENTIAL)
    if 'COLD' not in mc('ilm', 'tier', 'ls', 'local'):
        print(mc('ilm', 'tier', 'add', 'minio', 'local', 'COLD', '--endpoint', COLD_ENDPOINT,
                 '--access-key', CREDENTIAL, '--secret-key', CREDENTIAL, '--bucket', COLD_BUCKET))
    target = 'local/' + BUCKET
    if WEBHOOK not in mc('event', 'list', target):
        print(mc('event', 'add', target, WEBHOOK, '--event', 'put', '--prefix', 'docs/', '--suffix', '.pdf'))


def make_pdf(message, padding=0):
    """Generate a one-page PDF with offsets for its cross-reference table."""
    stream = f'BT /F1 12 Tf 72 720 Td ({message}) Tj ET\n'.encode() + b' ' * padding
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R '
        b'/Resources << /Font << /F1 5 0 R >> >> >>',
        f'<< /Length {len(stream)} >>\nstream\n'.encode() + stream + b'\nendstream',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    ]
    pdf = bytearray(b'%PDF-1.4\n')
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f'{number} 0 obj\n'.encode())
        pdf.extend(obj)
        pdf.extend(b'\nendobj\n')
    table_offset = len(pdf)
    pdf.extend(b'xref\n0 6\n0000000000 65535 f \n')
    for offset in offsets:
        pdf.extend(f'{offset:010d} 00000 n \n'.encode())
    pdf.extend(f'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{table_offset}\n%%EOF\n'.encode())
    return pdf


def original_attributes(filename):
    return {
        'ContentType': 'application/pdf',
        'Metadata': {'owner': 'user-12345', 'filename': filename},
        'Tagging': 'type=original&visibility=private',
    }


def prepare_documents(s3):
    contract = PREFIX + 'contract.pdf'
    for version in range(1, 4):
        s3.put_object(Bucket=BUCKET, Key=contract, Body=make_pdf(f'Contract version {version}'),
                      **original_attributes('contract.pdf'))
    s3.delete_object(Bucket=BUCKET, Key=contract)
    s3.put_object(Bucket=BUCKET, Key='public/example.txt', Body=b'Public example\n', ContentType='text/plain')

    big = PREFIX + 'big.pdf'
    # Leave room for the PDF header and cross-reference table inside the tenth part.
    pdf = make_pdf('Multipart exercise', padding=PART_SIZE * PART_COUNT - 1024)
    upload = s3.create_multipart_upload(Bucket=BUCKET, Key=big, **original_attributes('big.pdf'))
    params = {'Bucket': BUCKET, 'Key': big, 'UploadId': upload['UploadId']}
    try:
        parts = []
        for number in range(1, PART_COUNT + 1):
            data = pdf[(number - 1) * PART_SIZE:number * PART_SIZE]
            result = s3.upload_part(**params, PartNumber=number, Body=data)
            parts.append({'ETag': result['ETag'], 'PartNumber': number})
        s3.complete_multipart_upload(**params, MultipartUpload={'Parts': parts})
    except Exception:
        s3.abort_multipart_upload(**params)
        raise


def configure_bucket(s3):
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={'Status': 'Enabled'})
    s3.put_bucket_policy(Bucket=BUCKET, Policy=json.dumps({
        'Version': '2012-10-17',
        'Statement': [{
            'Effect': 'Allow', 'Principal': '*', 'Action': ['s3:GetObject'],
            'Resource': ['arn:aws:s3:::docvault/public/*'],
        }],
    }))
    s3.put_bucket_lifecycle_configuration(Bucket=BUCKET, LifecycleConfiguration={'Rules': [
        {
            'ID': 'ExpireOldVersions', 'Status': 'Enabled', 'Filter': {'Prefix': 'docs/'},
            'NoncurrentVersionExpiration': {'NoncurrentDays': 7},
        },
        {
            'ID': 'TransitionConverted', 'Status': 'Enabled',
            'Filter': {'And': {'Prefix': 'docs/', 'Tags': [{'Key': 'type', 'Value': 'converted'}]}},
            'Transitions': [{'Days': 1, 'StorageClass': 'COLD'}],
        },
    ]})


if __name__ == '__main__':
    configure_minio()
    s3 = s3_client(ENDPOINT)
    configure_bucket(s3)
    prepare_documents(s3)
    print('Preparation complete. The versioning check restores contract.pdf.')
