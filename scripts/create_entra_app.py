"""One-time setup: create the multi-tenant 'Jarvis Calendar' Entra app registration.

Signs in (device code) via Microsoft's public "Microsoft Graph Command Line Tools"
client with Application.ReadWrite.All, then creates a public-client app that can
only request delegated Calendars.Read (+ basic sign-in scopes).

Run: .venv\\Scripts\\python.exe scripts\\create_entra_app.py <tenant-domain>
"""

import sys

import httpx
import msal

GRAPH_CLI_CLIENT = "14d82eec-204b-4c2f-b7e8-296a70dab67e"
GRAPH_APP_ID = "00000003-0000-0000-c000-000000000000"
NAME = "Jarvis Calendar (local assistant)"
WANTED = ["Calendars.Read", "User.Read", "offline_access", "openid", "profile"]

if len(sys.argv) < 2:
    sys.exit("usage: python scripts/create_entra_app.py <your-tenant-domain, e.g. contoso.com>")
tenant = sys.argv[1]
app = msal.PublicClientApplication(GRAPH_CLI_CLIENT, authority=f"https://login.microsoftonline.com/{tenant}")
flow = app.initiate_device_flow(scopes=["Application.ReadWrite.All"])
print(flow["message"], flush=True)
tok = app.acquire_token_by_device_flow(flow)
if "access_token" not in tok:
    sys.exit(f"Sign-in failed: {tok.get('error_description', tok)}")
print("Signed in as", tok.get("id_token_claims", {}).get("preferred_username"), flush=True)

g = httpx.Client(base_url="https://graph.microsoft.com/v1.0",
                 headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=30)

sp = g.get("/servicePrincipals", params={"$filter": f"appId eq '{GRAPH_APP_ID}'",
                                         "$select": "oauth2PermissionScopes"}).raise_for_status().json()["value"][0]
scopes = {s["value"]: s["id"] for s in sp["oauth2PermissionScopes"]}
access = [{"id": scopes[w], "type": "Scope"} for w in WANTED]

existing = g.get("/applications", params={"$filter": f"displayName eq '{NAME}'"}).raise_for_status().json()["value"]
if existing:
    created = existing[0]
    print("Reusing existing app.")
else:
    created = g.post("/applications", json={
        "displayName": NAME,
        "signInAudience": "AzureADMultipleOrgs",
        "isFallbackPublicClient": True,
        "publicClient": {"redirectUris": ["https://login.microsoftonline.com/common/oauth2/nativeclient"]},
        "requiredResourceAccess": [{"resourceAppId": GRAPH_APP_ID, "resourceAccess": access}],
        "notes": "Read-only calendar access for the local Jarvis desktop assistant. Delegated Calendars.Read only.",
    }).raise_for_status().json()
    print("Created app.")
print(f"CLIENT_ID={created['appId']}")
print(f"AUDIENCE={created['signInAudience']} PUBLIC_CLIENT={created.get('isFallbackPublicClient')}")
