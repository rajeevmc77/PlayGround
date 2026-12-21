"""Photo column on the /users directory listing in app.py."""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("SESSION_SECRET", "test-secret")

import app  # noqa: E402

PHOTO_URL = "https://lh3.googleusercontent.com/a/abc=s100"


def _person(photos):
    return {
        "names": [{"displayName": "Asha Rao"}],
        "emailAddresses": [{"value": "asha@x.com"}],
        "photos": photos,
    }


def _photo(url, primary=True, default=False):
    return {"url": url, "default": default, "metadata": {"primary": primary}}


def _mock_service(method_chain_result: dict, *chain):
    service = MagicMock()
    node = service
    for name in chain:
        node = getattr(node, name).return_value
    node.execute.return_value = method_chain_result
    return service


class TestPrimaryPhotoUrl:
    def test_returns_primary_uploaded_photo(self):
        assert app.primary_photo_url(_person([_photo(PHOTO_URL)])) == PHOTO_URL

    def test_prefers_primary_over_first(self):
        photos = [_photo("https://other", primary=False), _photo(PHOTO_URL)]
        assert app.primary_photo_url(_person(photos)) == PHOTO_URL

    def test_default_generated_avatar_is_ignored(self):
        assert app.primary_photo_url(_person([_photo(PHOTO_URL, default=True)])) is None

    def test_no_photos_key(self):
        assert app.primary_photo_url({"names": []}) is None

    def test_empty_photos_list(self):
        assert app.primary_photo_url(_person([])) is None

    def test_no_primary_photo(self):
        assert app.primary_photo_url(_person([_photo(PHOTO_URL, primary=False)])) is None


class TestFetchersIncludePhoto:
    def test_people_api_requests_photos_and_returns_url(self):
        service = _mock_service(
            {"people": [_person([_photo(PHOTO_URL)])]}, "people", "listDirectoryPeople"
        )
        with patch.object(app, "build", return_value=service):
            ok, users, err = app.fetch_people_api(MagicMock())
        assert ok and err is None
        assert users[0]["photo"] == PHOTO_URL
        read_mask = service.people.return_value.listDirectoryPeople.call_args.kwargs["readMask"]
        assert "photos" in read_mask.split(",")

    def test_admin_sdk_uses_thumbnail_photo_url(self):
        user = {
            "name": {"fullName": "Asha Rao"},
            "primaryEmail": "asha@x.com",
            "thumbnailPhotoUrl": PHOTO_URL,
        }
        service = _mock_service({"users": [user]}, "users", "list")
        with patch.object(app, "build", return_value=service):
            ok, users, _ = app.fetch_admin_sdk(MagicMock())
        assert ok and users[0]["photo"] == PHOTO_URL

    def test_admin_sdk_without_thumbnail(self):
        user = {"name": {"fullName": "Asha Rao"}, "primaryEmail": "asha@x.com"}
        service = _mock_service({"users": [user]}, "users", "list")
        with patch.object(app, "build", return_value=service):
            _, users, _ = app.fetch_admin_sdk(MagicMock())
        assert users[0]["photo"] is None


# The photo column's rendering (icon size, alt text, dash when missing, a hostile URL kept
# out of the markup) moved from app.render_table to static/users_page.mjs when /users started
# rendering /api/users's JSON; those checks live in tests/js/users_page.test.mjs.
