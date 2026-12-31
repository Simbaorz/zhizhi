import json
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from zhizhi_platform.iam.passwords import hash_password
from zhizhi_portal_api.app import create_app
from zhizhi_portal_api.settings import PortalSettings


class TestPasswords:
    async def decrypt_async(self, value):
        return value

    def public_key_payload(self):
        return {"algorithm": "RSA-OAEP-256", "key_id": "test-only", "public_key_pem": "test-only"}


@pytest.fixture
async def gateway(tmp_path):
    platform = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/platform.db")
    portal = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/portal.db")
    async with platform.begin() as db:
        await db.execute(
            text(
                "CREATE TABLE zhizhi_tenant (id TEXT,tenant_code TEXT,tenant_name TEXT,status TEXT)"
            )
        )
        await db.execute(
            text(
                "INSERT INTO zhizhi_tenant VALUES ('t1','DEMO','Demo','active'),('t2','OTHER','Other','active')"
            )
        )
        await db.execute(
            text(
                "CREATE TABLE zhizhi_organization_unit (id TEXT,tenant_id TEXT,parent_id TEXT,name TEXT,sort_order INTEGER,status TEXT)"
            )
        )
        await db.execute(
            text(
                "INSERT INTO zhizhi_organization_unit VALUES ('division','t1',NULL,'Division',0,'active'),('team','t1','division','Team',0,'active'),('squad','t1','team','Squad',0,'active'),('foreign','t2',NULL,'Foreign',0,'active')"
            )
        )
        await db.execute(
            text(
                "CREATE TABLE zhizhi_admin_user (id TEXT,username TEXT,normalized_username TEXT,display_name TEXT,email TEXT,password_hash TEXT,token_version INTEGER,is_super INTEGER,status TEXT)"
            )
        )
        await db.execute(
            text(
                "INSERT INTO zhizhi_admin_user VALUES ('admin','admin','ADMIN','Admin','',:password,0,1,'active'),('ordinary','ordinary','ORDINARY','Ordinary','',:password,0,0,'active')"
            ),
            {"password": hash_password("test-password-123")},
        )
    calls = []

    def upstream(request):
        calls.append(request)
        if request.url.path.endswith("/stream"):
            return httpx.Response(
                200,
                content=b"event: done\ndata: {}\n\n",
                headers={"content-type": "text/event-stream"},
            )
        if request.url.path.endswith("skills") or request.url.path.endswith("scenes"):
            return httpx.Response(200, json={"items": []})
        return httpx.Response(200, json={"ok": True})

    http = httpx.AsyncClient(base_url="http://agent.test", transport=httpx.MockTransport(upstream))
    app = create_app(
        settings=PortalSettings(cookie_secure=False),
        platform_engine=platform,
        portal_engine=portal,
        password_transport=TestPasswords(),
        http_client=http,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://portal.test"
        ) as client:
            yield client, platform, calls
    await http.aclose()


async def login(client, username="admin", admin=True):
    prefix = "/api/admin/auth" if admin else "/api/auth"
    response = await client.post(
        prefix + "/login", json={"username": username, "encrypted_password": "test-password-123"}
    )
    assert response.status_code == 200, response.text
    csrf = client.cookies.get(f"zhizhi_portal_{'admin' if admin else 'user'}_csrf")
    return {"x-csrf-token": csrf}


async def account(client, headers, username="demo"):
    response = await client.post(
        "/api/admin/accounts",
        headers=headers,
        json={
            "username": username,
            "display_name": username,
            "encrypted_password": "test-password-123",
            "scopes": [{"tenant_id": "t1", "organization_unit_id": ""}],
        },
    )
    assert response.status_code == 201, response.text
    assert "password_hash" not in response.json()
    return response.json()


async def test_login_csrf_and_platform_is_read_only(gateway):
    client, platform, _ = gateway
    assert (await client.get("/api/admin/accounts")).status_code == 401
    assert (
        await client.post(
            "/api/admin/auth/login",
            json={"username": "ordinary", "encrypted_password": "test-password-123"},
        )
    ).status_code == 401
    headers = await login(client)
    assert (
        await client.post("/api/admin/accounts", json={"display_name": "Demo"})
    ).status_code == 403
    created = await account(client, headers)
    async with platform.connect() as db:
        tables = (
            await db.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'portal_%'")
            )
        ).all()
        assert tables == []
        await db.execute(text("UPDATE zhizhi_admin_user SET token_version=1 WHERE id='admin'"))
        await db.commit()
    assert (await client.get("/api/admin/accounts")).status_code == 401
    assert created["scopes"][0]["organization_unit_id"] == ""


async def test_root_and_arbitrary_depth_scopes(gateway):
    client, _, _ = gateway
    await login(client)
    response = await client.get("/api/admin/organization/tenants/t1/scopes")
    scopes = response.json()
    assert scopes[0]["organization_unit_id"] == ""
    assert next(item for item in scopes if item["organization_unit_id"] == "squad")[
        "organization_path"
    ] == ["Division", "Team", "Squad"]
    assert all(item["organization_unit_id"] != "foreign" for item in scopes)


async def test_server_injects_context_and_forbids_spoofed_identity(gateway):
    client, _, calls = gateway
    admin_headers = await login(client)
    created = await account(client, admin_headers)
    user_headers = await login(client, "demo", False)
    conversation = (
        await client.post(
            "/api/conversations",
            headers=user_headers,
            json={"scope_id": created["scopes"][0]["id"]},
        )
    ).json()
    id = conversation["id"]
    response = await client.get(
        f"/api/conversations/{id}/capabilities",
        params={"tenant_code": "OTHER", "principal_id": "admin"},
    )
    assert response.status_code == 200
    assert dict(calls[-1].url.params)["tenant_code"] == "DEMO"
    assert dict(calls[-1].url.params)["principal_id"] == created["id"]
    bad = await client.post(
        f"/api/conversations/{id}/chat/stream",
        headers=user_headers,
        json={"content": "Hello", "request_id": "r1", "principal_id": "other"},
    )
    assert bad.status_code == 422
    good = await client.post(
        f"/api/conversations/{id}/chat/stream",
        headers=user_headers,
        json={"content": "Hello", "request_id": "r1"},
    )
    assert good.status_code == 200
    assert json.loads(calls[-1].content)["principal_id"] == created["id"]
    directory = (await client.get("/api/conversations")).json()
    assert directory["items"][0]["title"] == "Hello"
    patch = await client.patch(
        f"/api/conversations/{id}", headers=user_headers, json={"archived": True}
    )
    assert patch.status_code == 200
    assert (
        await client.post(
            f"/api/conversations/{id}/chat/stream",
            headers=user_headers,
            json={"content": "Hello", "request_id": "r2"},
        )
    ).status_code == 409


async def test_revoke_scope_and_password_reset_revoke_access(gateway):
    client, _, _ = gateway
    admin_headers = await login(client)
    created = await account(client, admin_headers)
    user_headers = await login(client, "demo", False)
    conversation = (
        await client.post(
            "/api/conversations",
            headers=user_headers,
            json={"scope_id": created["scopes"][0]["id"]},
        )
    ).json()
    await client.patch(
        "/api/admin/accounts/" + created["id"],
        headers=admin_headers,
        json={"display_name": "Demo", "scopes": []},
    )
    assert (
        await client.get("/api/conversations/" + conversation["id"] + "/messages")
    ).status_code == 403
    await client.patch(
        "/api/admin/accounts/" + created["id"],
        headers=admin_headers,
        json={"display_name": "Demo", "encrypted_password": "another-password-123", "scopes": []},
    )
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_users_cannot_access_other_users_conversations(gateway):
    client, _, _ = gateway
    headers = await login(client)
    first = await account(client, headers)
    await account(client, headers, "second")
    user_headers = await login(client, "demo", False)
    convo = (
        await client.post(
            "/api/conversations", headers=user_headers, json={"scope_id": first["scopes"][0]["id"]}
        )
    ).json()
    await login(client, "second", False)
    assert (await client.get("/api/conversations/" + convo["id"] + "/messages")).status_code == 404
    assert (
        await client.post(
            "/api/conversations",
            headers={"x-csrf-token": client.cookies.get("zhizhi_portal_user_csrf")},
            json={"scope_id": first["scopes"][0]["id"]},
        )
    ).status_code == 403


async def test_login_attempts_are_bounded(gateway):
    client, _, _ = gateway
    for _ in range(5):
        assert (
            await client.post(
                "/api/auth/login", json={"username": "missing", "encrypted_password": "wrong"}
            )
        ).status_code == 401
    assert (
        await client.post(
            "/api/auth/login", json={"username": "missing", "encrypted_password": "wrong"}
        )
    ).status_code == 429


async def test_stream_resume_forwards_cursor_and_last_event_id(gateway):
    client, _, calls = gateway
    admin_headers = await login(client)
    created = await account(client, admin_headers)
    user_headers = await login(client, "demo", False)
    conversation = (
        await client.post(
            "/api/conversations",
            headers=user_headers,
            json={"scope_id": created["scopes"][0]["id"]},
        )
    ).json()
    conv_id = conversation["id"]
    resp = await client.get(
        f"/api/conversations/{conv_id}/chat/stream/resume",
        params={"run_id": "run-123", "after_id": "1700000000000-1"},
        headers={"Last-Event-ID": "1700000000000-1"},
    )
    assert resp.status_code == 200
    forwarded = calls[-1]
    assert forwarded.url.path == "/api/agent/chat/stream/resume"
    assert dict(forwarded.url.params)["run_id"] == "run-123"
    assert dict(forwarded.url.params)["after_id"] == "1700000000000-1"
    assert dict(forwarded.url.params)["principal_id"] == created["id"]
    assert forwarded.headers.get("last-event-id") == "1700000000000-1"


async def test_conversations_time_range_filter_and_pagination(tmp_path):
    platform = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/platform.db")
    portal = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/portal.db")
    async with platform.begin() as db:
        await db.execute(
            text(
                "CREATE TABLE zhizhi_tenant (id TEXT,tenant_code TEXT,tenant_name TEXT,status TEXT)"
            )
        )
        await db.execute(text("INSERT INTO zhizhi_tenant VALUES ('t1','DEMO','Demo','active')"))
        await db.execute(
            text(
                "CREATE TABLE zhizhi_organization_unit (id TEXT,tenant_id TEXT,parent_id TEXT,name TEXT,sort_order INTEGER,status TEXT)"
            )
        )
        await db.execute(
            text(
                "CREATE TABLE zhizhi_admin_user (id TEXT,username TEXT,normalized_username TEXT,display_name TEXT,email TEXT,password_hash TEXT,token_version INTEGER,is_super INTEGER,status TEXT)"
            )
        )
        await db.execute(
            text(
                "INSERT INTO zhizhi_admin_user VALUES ('admin','admin','ADMIN','Admin','',:password,0,1,'active')"
            ),
            {"password": hash_password("test-password-123")},
        )
    http = httpx.AsyncClient(
        base_url="http://agent.test",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"ok": True})),
    )
    app = create_app(
        settings=PortalSettings(cookie_secure=False),
        platform_engine=platform,
        portal_engine=portal,
        password_transport=TestPasswords(),
        http_client=http,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://portal.test"
        ) as client:
            admin_headers = await login(client)
            created = await account(client, admin_headers)
            user_headers = await login(client, "demo", False)
            scope_id = created["scopes"][0]["id"]
            ids = []
            for _ in range(4):
                row = (
                    await client.post(
                        "/api/conversations",
                        headers=user_headers,
                        json={"scope_id": scope_id},
                    )
                ).json()
                ids.append(row["id"])

            now = time.time()
            # Set ages: ids[0]=10 days ago, ids[1]=5 days ago, ids[2]=2 days ago, ids[3]=1 hour ago
            timestamps = [
                now - 10 * 86400,
                now - 5 * 86400,
                now - 2 * 86400,
                now - 3600,
            ]
            async with portal.begin() as db:
                for conv_id, ts in zip(ids, timestamps, strict=True):
                    await db.execute(
                        text("UPDATE portal_conversation SET updated_at=:ts WHERE id=:id"),
                        {"ts": ts, "id": conv_id},
                    )

            start_3d = (datetime.now(UTC) - timedelta(days=3)).isoformat()
            recent = (
                await client.get(
                    "/api/conversations",
                    params={"start_time": start_3d, "limit": 1, "offset": 0},
                )
            ).json()
            assert recent["total"] == 2
            assert recent["has_more"] is True
            assert [item["id"] for item in recent["items"]] == [ids[3]]

            page2 = (
                await client.get(
                    "/api/conversations",
                    params={"start_time": start_3d, "limit": 1, "offset": 1},
                )
            ).json()
            assert page2["total"] == 2
            assert page2["has_more"] is False
            assert [item["id"] for item in page2["items"]] == [ids[2]]

            mid_start = (datetime.now(UTC) - timedelta(days=6)).isoformat()
            mid_end = (datetime.now(UTC) - timedelta(days=4)).isoformat()
            bounded = (
                await client.get(
                    "/api/conversations",
                    params={"start_time": mid_start, "end_time": mid_end},
                )
            ).json()
            assert bounded["total"] == 1
            assert [item["id"] for item in bounded["items"]] == [ids[1]]

            bad_fmt = await client.get("/api/conversations", params={"start_time": "not-a-date"})
            assert bad_fmt.status_code == 400
            bad_order = await client.get(
                "/api/conversations",
                params={"start_time": mid_end, "end_time": mid_start},
            )
            assert bad_order.status_code == 400
    await http.aclose()


async def test_conversations_optional_scope_id_isolation(gateway):
    client, _, _ = gateway
    admin_headers = await login(client)
    created = (
        await client.post(
            "/api/admin/accounts",
            headers=admin_headers,
            json={
                "username": "multi",
                "display_name": "Multi Scope",
                "encrypted_password": "test-password-123",
                "scopes": [
                    {"tenant_id": "t1", "organization_unit_id": ""},
                    {"tenant_id": "t1", "organization_unit_id": "team"},
                ],
            },
        )
    ).json()
    scope_root = created["scopes"][0]["id"]
    scope_team = created["scopes"][1]["id"]
    user_headers = await login(client, "multi", False)

    conv_root = (
        await client.post("/api/conversations", headers=user_headers, json={"scope_id": scope_root})
    ).json()
    conv_team = (
        await client.post("/api/conversations", headers=user_headers, json={"scope_id": scope_team})
    ).json()

    # Without scope_id: returns all scopes for this account
    all_page = (await client.get("/api/conversations")).json()
    assert all_page["total"] == 2
    assert {item["id"] for item in all_page["items"]} == {conv_root["id"], conv_team["id"]}

    # With scope_id: strictly isolates to that scope
    root_page = (await client.get("/api/conversations", params={"scope_id": scope_root})).json()
    assert root_page["total"] == 1
    assert [item["id"] for item in root_page["items"]] == [conv_root["id"]]

    team_page = (await client.get("/api/conversations", params={"scope_id": scope_team})).json()
    assert team_page["total"] == 1
    assert [item["id"] for item in team_page["items"]] == [conv_team["id"]]

    # Unauthorized or unknown scope_id is rejected
    forbidden = await client.get("/api/conversations", params={"scope_id": "unknown-scope"})
    assert forbidden.status_code == 403
