"""Step 4: duplicate detection no longer leaks across users; storage ids are per-document."""
import app.services.blob_storage as blob_mod

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _upload(client, headers, content=PDF, name="invoice.pdf"):
    return client.post("/api/v1/documents/upload", headers=headers,
                       files={"file": (name, content, "application/pdf")})


def test_same_user_duplicate_is_reported(client, make_user):
    _, h = make_user()
    first = _upload(client, h)
    assert first.status_code == 200
    again = _upload(client, h)
    assert again.status_code == 409
    assert again.json()["detail"]["document_id"] == first.json()["document_id"]


def test_other_users_file_is_not_revealed(client, make_user):
    alice, alice_h = make_user()
    _, bob_h = make_user()
    a = _upload(client, alice_h, name="alice-private.pdf").json()

    r = _upload(client, bob_h, name="bob-copy.pdf")
    assert r.status_code == 200, "Bob must not be told Alice already has this file"
    body = r.text
    assert a["document_id"] not in body
    assert "alice-private.pdf" not in body
    assert str(alice.id) not in body
    assert r.json()["document_id"] != a["document_id"]


def test_duplicate_response_has_no_uploader_identity(client, make_user):
    user, h = make_user()
    _upload(client, h)
    detail = _upload(client, h).json()["detail"]
    assert "uploaded_by" not in detail
    assert str(user.id) not in str(detail)


def test_cloudinary_public_id_is_unique_per_document(client, make_user, monkeypatch):
    saved = []

    def fake_save(file_bytes, filename, content_type, public_id=None):
        saved.append(public_id)
        return {"url": f"https://cdn.example/{public_id}", "public_id": public_id}

    monkeypatch.setattr(blob_mod, "is_configured", lambda: True)
    monkeypatch.setattr(blob_mod, "save", fake_save)

    _, a_h = make_user()
    _, b_h = make_user()
    assert _upload(client, a_h).status_code == 200
    assert _upload(client, b_h).status_code == 200
    assert len(saved) == 2 and saved[0] != saved[1]

    import hashlib
    assert hashlib.sha256(PDF).hexdigest() not in saved  # not derivable from content
