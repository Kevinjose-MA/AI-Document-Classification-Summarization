"""Proves the harness isolation guarantees hold."""
import socket

import mongoengine
import mongomock
import pytest


def test_db_is_mongomock():
    db = mongoengine.get_db()
    assert isinstance(db.client, mongomock.MongoClient)


def test_outbound_network_blocked():
    with pytest.raises(RuntimeError, match="blocked"):
        socket.getaddrinfo("example.com", 443)
    s = socket.socket()
    try:
        with pytest.raises(RuntimeError, match="blocked"):
            s.connect(("93.184.216.34", 443))
    finally:
        s.close()


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
