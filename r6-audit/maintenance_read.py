"""Cloud-side maintenance fence, called before repair. Hold for drain before host work."""
def g4_maintenance():
    import boto3
    from botocore.config import Config
    db = boto3.client('dynamodb', region_name='ap-southeast-2',
                      config=Config(connect_timeout=2, read_timeout=2, retries={'total_max_attempts':2}))
    r = db.get_item(TableName='luanti-g4-world-maintenance',
                    Key={'Resource': {'S':'G4-world'}}, ConsistentRead=True,
                    ProjectionExpression='#s', ExpressionAttributeNames={'#s':'Stage'})
    if 'Item' not in r:
        return False
    # The existing synchronous SHORT lock protects host jobs. It does not grant
    # R1 a maintenance window. Never suppress cloud recovery for normal backups.
    return r['Item'].get('Stage', {}).get('S') != 'SHORT'
