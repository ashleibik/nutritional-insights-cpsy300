"""
Phase 3: login and registration endpoints (Seksan)

  POST /api/auth/register        {name, email, password} -> 201 {token, user}
  POST /api/auth/login           {email, password}       -> 200 {token, user}
  GET  /api/auth/github/login    -> 302 to GitHub's "Authorize" page
  GET  /api/auth/github/callback -> GitHub sends the user back here with ?code=
                                    -> 302 to the dashboard with #token=...
  GET  /api/auth/me              (Bearer token) -> {name, email, provider}

Errors are always {"error": "..."}: 400 bad input, 401 bad login or token,
409 email already registered.

Users are stored in Cosmos DB, container "users", partition key /id.
  - id is the lower-cased email (or "github:<login>" if GitHub hides the email)
  - only a bcrypt hash of the password is stored, never the password itself
  - Cosmos DB encrypts all stored data at rest by default (service-managed keys)

Settings (Function App > Environment variables):
  COSMOS_ENDPOINT, COSMOS_KEY, COSMOS_DATABASE   shared with data_bp.py
  JWT_SECRET                                     see auth_utils.py
  GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET         from the GitHub OAuth App
  FRONTEND_URL                                   the Static Web App URL
  GITHUB_REDIRECT_URI  optional; defaults to <this function app>/api/auth/github/callback
"""

import json
import logging
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import azure.functions as func
import bcrypt
from azure.cosmos import CosmosClient
from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosResourceNotFoundError

from auth_utils import create_token, decode_token, get_current_user, json_error, unauthorized

auth_bp = func.Blueprint()

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD = 8
MAX_PASSWORD_BYTES = 72  # bcrypt only uses the first 72 bytes, so reject longer ones
STATE_COOKIE = "gh_oauth_state"

_users = None


def users_container():
    """Cosmos "users" container, created once per function instance and reused."""
    global _users
    if _users is None:
        client = CosmosClient(os.environ["COSMOS_ENDPOINT"], credential=os.environ["COSMOS_KEY"])
        db = client.get_database_client(os.getenv("COSMOS_DATABASE", "diet-analysis"))
        _users = db.get_container_client("users")
    return _users


def public_user(doc):
    """The fields that are safe to send to the browser (never the hash)."""
    return {"name": doc["name"], "email": doc.get("email", ""), "provider": doc["provider"]}


def json_ok(data, status=200, headers=None):
    return func.HttpResponse(
        json.dumps(data), status_code=status, mimetype="application/json", headers=headers
    )


def read_json(req):
    try:
        body = req.get_json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def find_user(user_id):
    try:
        return users_container().read_item(item=user_id, partition_key=user_id)
    except CosmosResourceNotFoundError:
        return None


# ---------------------------------------------------------------- email/password

@auth_bp.route(route="auth/register", methods=["POST"])
def register(req: func.HttpRequest) -> func.HttpResponse:
    body = read_json(req)
    if body is None:
        return json_error("Request body must be JSON", 400)

    name = str(body.get("name", "")).strip()
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))

    if not name:
        return json_error("Name is required", 400)
    if not EMAIL_RE.match(email):
        return json_error("A valid email is required", 400)
    if len(password) < MIN_PASSWORD:
        return json_error(f"Password must be at least {MIN_PASSWORD} characters", 400)
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return json_error("Password is too long", 400)

    # bcrypt: gensalt() makes a new random salt for every user, and the cost
    # factor (12) makes each guess slow for anyone who steals the database.
    # The salt is stored inside the hash string, e.g. "$2b$12$<salt><hash>".
    password_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12))

    user = {
        "id": email,
        "name": name,
        "email": email,
        "provider": "email",
        "password_hash": password_hash.decode("utf-8"),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        # create_item fails if the id already exists, so two people can't
        # register the same email even at the same moment.
        users_container().create_item(user)
    except CosmosResourceExistsError:
        return json_error("An account with this email already exists", 409)

    logging.info("Registered new user %s", email)
    return json_ok({"token": create_token(user), "user": public_user(user)}, status=201)


@auth_bp.route(route="auth/login", methods=["POST"])
def login(req: func.HttpRequest) -> func.HttpResponse:
    body = read_json(req)
    if body is None:
        return json_error("Request body must be JSON", 400)

    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    if not email or not password:
        return json_error("Email and password are required", 400)

    user = find_user(email)
    stored = (user or {}).get("password_hash")
    # Same message for "no such user" and "wrong password", so the API doesn't
    # tell an attacker which emails are registered.
    if not stored or len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return unauthorized("Invalid email or password")
    if not bcrypt.checkpw(password.encode("utf-8"), stored.encode("utf-8")):
        return unauthorized("Invalid email or password")

    return json_ok({"token": create_token(user), "user": public_user(user)})


@auth_bp.route(route="auth/me", methods=["GET"])
def me(req: func.HttpRequest) -> func.HttpResponse:
    user = get_current_user(req)
    if user is None:
        return unauthorized()
    return json_ok({"name": user["name"], "email": user["email"], "provider": user["provider"]})


# ---------------------------------------------------------------- GitHub OAuth

def github_redirect_uri(req):
    configured = os.getenv("GITHUB_REDIRECT_URI")
    if configured:
        return configured
    parts = urllib.parse.urlsplit(req.url)
    return f"{parts.scheme}://{parts.netloc}/api/auth/github/callback"


def frontend_redirect(fragment):
    """Send the browser back to the dashboard with data after the # sign.

    The part after # is never sent to any server, so the token doesn't end up
    in web server logs. The frontend reads it and then clears it from the URL.
    """
    url = os.environ["FRONTEND_URL"].rstrip("/") + "/#" + urllib.parse.urlencode(fragment)
    return func.HttpResponse(
        status_code=302,
        headers={
            "Location": url,
            # Delete the one-time state cookie.
            "Set-Cookie": f"{STATE_COOKIE}=; Max-Age=0; Path=/api/auth/github; HttpOnly; Secure; SameSite=Lax",
        },
    )


def github_api(url, data=None, token=None):
    """Small JSON HTTP call to GitHub using the standard library."""
    headers = {"Accept": "application/json", "User-Agent": "nutritional-insights-dashboard"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = urllib.parse.urlencode(data).encode() if data else None
    request = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(request, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def read_cookie(req, name):
    for part in req.headers.get("Cookie", "").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return None


@auth_bp.route(route="auth/github/login", methods=["GET"])
def github_login(req: func.HttpRequest) -> func.HttpResponse:
    # "state" protects against CSRF: a random value we send to GitHub and also
    # keep in a short-lived cookie. GitHub returns it unchanged, and the callback
    # only continues if the two match, so nobody can trick a browser into
    # finishing a login it didn't start.
    nonce = secrets.token_urlsafe(24)
    state = create_token(
        {"id": nonce}, extra_claims={"purpose": "github_state"}, expires_in=timedelta(minutes=10)
    )
    params = {
        "client_id": os.environ["GITHUB_CLIENT_ID"],
        "redirect_uri": github_redirect_uri(req),
        "scope": "read:user user:email",
        "state": state,
    }
    return func.HttpResponse(
        status_code=302,
        headers={
            "Location": "https://github.com/login/oauth/authorize?" + urllib.parse.urlencode(params),
            "Set-Cookie": f"{STATE_COOKIE}={nonce}; Max-Age=600; Path=/api/auth/github; HttpOnly; Secure; SameSite=Lax",
        },
    )


@auth_bp.route(route="auth/github/callback", methods=["GET"])
def github_callback(req: func.HttpRequest) -> func.HttpResponse:
    code = req.params.get("code")
    state = decode_token(req.params.get("state"))
    cookie_nonce = read_cookie(req, STATE_COOKIE)

    # 1. Check state: signed by us, not expired, and matches this browser's cookie.
    if (
        not code
        or not state
        or state.get("purpose") != "github_state"
        or not cookie_nonce
        or not secrets.compare_digest(state.get("sub", ""), cookie_nonce)
    ):
        return frontend_redirect({"error": "github_login_failed"})

    try:
        # 2. Trade the one-time code for a GitHub access token. This call sends
        #    our client secret, which is why it happens on the server and never
        #    in the browser.
        token_resp = github_api(
            "https://github.com/login/oauth/access_token",
            data={
                "client_id": os.environ["GITHUB_CLIENT_ID"],
                "client_secret": os.environ["GITHUB_CLIENT_SECRET"],
                "code": code,
                "redirect_uri": github_redirect_uri(req),
            },
        )
        gh_token = token_resp.get("access_token")
        if not gh_token:
            raise ValueError(f"GitHub did not return a token: {token_resp.get('error')}")

        # 3. Ask GitHub who this is.
        profile = github_api("https://api.github.com/user", token=gh_token)
        email = profile.get("email")
        if not email:
            # Many users hide their email; the user:email scope lets us read the
            # primary verified one.
            emails = github_api("https://api.github.com/user/emails", token=gh_token)
            email = next(
                (e["email"] for e in emails if e.get("primary") and e.get("verified")), None
            )
    except (urllib.error.URLError, ValueError, KeyError):
        logging.exception("GitHub OAuth exchange failed")
        return frontend_redirect({"error": "github_login_failed"})

    login_name = profile["login"]
    user_id = email.lower() if email else f"github:{login_name}"

    # 4. Find or create the user in Cosmos. No password: GitHub vouched for them.
    #    If they registered with email/password before, keep that hash so both
    #    ways of logging in keep working.
    user = find_user(user_id) or {
        "id": user_id,
        "email": email.lower() if email else "",
        "provider": "github",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    user["name"] = user.get("name") or profile.get("name") or login_name
    user["github_login"] = login_name
    user["github_id"] = profile["id"]
    users_container().upsert_item(user)

    # 5. Issue our own JWT, exactly like a normal login, and go back to the dashboard.
    session_user = dict(user, provider="github")
    logging.info("GitHub login for %s", user_id)
    return frontend_redirect({"token": create_token(session_user)})
