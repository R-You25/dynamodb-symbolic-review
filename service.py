"""A small DynamoDB-style CRUD application. No AWS credentials needed."""
class ConditionalFailed(Exception): pass
class Unavailable(Exception): pass

class FakeTable:
    """Subset of DynamoDB Table API. Atomic single-item operations, definite pre-write failure."""
    def __init__(self, rows=None, fail=False):
        self.rows = dict(rows or {})
        self.fail = fail
    def get_item(self, *, Key, ConsistentRead):
        if self.fail: raise Unavailable()
        if ConsistentRead is not True: raise NotImplementedError('strong read only')
        k = (Key['PK'], Key['SK'])
        return {'Item': {**Key, 'data': self.rows[k]}} if k in self.rows else {}
    def put_item(self, *, Item, ConditionExpression=None):
        if self.fail: raise Unavailable()
        k = (Item['PK'], Item['SK'])
        if ConditionExpression not in (None, 'attribute_not_exists(PK)'): raise NotImplementedError()
        if ConditionExpression and k in self.rows: raise ConditionalFailed()
        self.rows[k] = Item['data']
        return {}
    def delete_item(self, *, Key, ConditionExpression=None):
        if self.fail: raise Unavailable()
        k = (Key['PK'], Key['SK'])
        if ConditionExpression not in (None, 'attribute_exists(PK)'): raise NotImplementedError()
        if ConditionExpression and k not in self.rows: raise ConditionalFailed()
        self.rows.pop(k, None)
        return {}

# All functions take the authenticated actor separately from the requested owner.
# Response is (HTTP status, text). Blank text for non-read responses.
def create(table, actor, owner, item, data, authenticated):
    if not authenticated:
        return 401, ''
    if actor != owner:
        return 403, ''
    try:
        table.put_item(Item={'PK': owner, 'SK': item, 'data': data},
                       ConditionExpression='attribute_not_exists(PK)')
    except ConditionalFailed:
        return 409, ''
    except Unavailable:
        return 503, ''
    return 201, ''


def read(table, actor, owner, item, data, authenticated):
    if not authenticated:
        return 401, ''
    if actor != owner:
        return 403, ''
    try:
        response = table.get_item(Key={'PK': owner, 'SK': item}, ConsistentRead=True)
    except Unavailable:
        return 503, ''
    if 'Item' not in response:
        return 404, ''
    return 200, response['Item']['data']


def delete(table, actor, owner, item, data, authenticated):
    if not authenticated:
        return 401, ''
    if actor != owner:
        return 403, ''
    try:
        table.delete_item(Key={'PK': owner, 'SK': item},
                          ConditionExpression='attribute_exists(PK)')
    except ConditionalFailed:
        return 404, ''
    except Unavailable:
        return 503, ''
    return 204, ''
