import hashlib
import json

from sqlalchemy import text


def query(connection, sql, **params):
    return connection.execute(text(sql), params)


def rows(connection, sql, **params):
    return query(connection, sql, **params).mappings().all()


def one(connection, sql, **params):
    return query(connection, sql, **params).mappings().first()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()
