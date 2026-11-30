# Live chat setup (Firebase, free tier)

Two people log in with their own email + password and chat by typing each other's email address.
You set this up **once**; your users never need a key.

## 1. Create the Firebase project
1. Go to https://console.firebase.google.com and click **Add project** (Google Analytics can be off).
2. **Build → Authentication → Get started → Sign-in method → Email/Password → Enable → Save.**
3. **Build → Realtime Database → Create database** (pick a region near you, e.g. Singapore; start in *locked mode*).
4. Copy the database URL shown at the top of the Realtime Database page, e.g.
   `https://myproject-default-rtdb.asia-southeast1.firebasedatabase.app`
5. **Project settings (gear) → General → Web API Key** - copy it.

## 2. Paste the security rules (Realtime Database → Rules → Publish)

**Step A - start with these simple rules to test** (any logged-in user can read/write chats):
```json
{ "rules": { "rooms": { ".read": "auth != null", ".write": "auth != null" } } }
```

**Step B - then switch to private rules** (only the two people whose emails are in the room can read it):
```json
{
  "rules": {
    "rooms": {
      "$room": {
        ".read":  "auth != null && $room.contains('|' + auth.token.email.replace('.', ',') + '|')",
        ".write": "auth != null && $room.contains('|' + auth.token.email.replace('.', ',') + '|')",
        "messages": {
          "$msg": {
            ".validate": "newData.hasChildren(['from','text','ts']) && newData.child('from').val().toLowerCase() == auth.token.email.toLowerCase() && newData.child('text').isString() && newData.child('text').val().length <= 2000"
          }
        }
      }
    }
  }
}
```
If chat stops working after Step B, the rules are the cause (the app shows "database refused access") -
go back to Step A and tell me the exact message.

## 3. Put the keys in the app
- Quick test: open the app → **Chat / Feedback** → **⚙** → paste the **Firebase Web API key** and
  **database URL** → Save.
- For everyone: set `FIREBASE_API_KEY` and `FIREBASE_DB_URL` at the top of `livechat.py` before building.
  (The web API key is not a secret; the rules above protect the data.)

## 4. Test with two accounts
1. Start the app twice (two PCs, or two copies on one PC). Open **Chat / Feedback → Live chat** in both.
2. Account A: enter email + password (6+ characters) → **Sign up**. Account B: same with another email.
3. A types B's email in **Chat with** → **Open**. B types A's email → **Open**. Type and press Enter.
   New messages appear within about 2-3 seconds. A dot appears on the Chat button when the panel is closed.

Notes: passwords are handled by Firebase, never stored by the app (only the last email is remembered).
Messages and emails are personal data - tell your users, and check Firebase's current free-tier limits.
