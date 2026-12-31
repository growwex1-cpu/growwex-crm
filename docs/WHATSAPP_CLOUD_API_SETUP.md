# WhatsApp Cloud API setup guide (Growwex Engage)

Written for a non-developer. Meta renames menus from time to time; if a label below differs slightly, look for the nearest
match. **An approved Meta Business account is not the same as a working API connection**: you still need the six items
below, and the page in Growwex only says "Connected" after a real test succeeds.

## What you will collect
| Item | Where it goes in Growwex |
|---|---|
| WhatsApp Business Account ID (WABA ID) | Credentials > WABA ID |
| Phone Number ID | Credentials > Phone Number ID |
| Meta App ID | Credentials > Meta App ID |
| App Secret | Credentials > App secret |
| Access Token (permanent) | Credentials > Access token |
| Webhook Verify Token (you invent it, or Growwex generates it) | Credentials / Webhook |

## 0. Before anything: the server needs an encryption key (once, by whoever hosts Growwex)
Growwex stores your token and secrets encrypted. It refuses to store them without a key.
1. Generate a key (any computer with Python and the project installed):
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
2. Put it in the hosting environment as **ENGAGE_ENCRYPTION_KEY** (Render: Environment > Add variable). Never commit it,
   never email it. If you lose it, saved secrets cannot be read and must be typed in again.
3. Optional: **PUBLIC_BASE_URL** (for example `https://yourapp.onrender.com`) so the webhook URL shown is always correct.
4. Optional: set **WHATSAPP_ACCESS_TOKEN**, **WHATSAPP_APP_SECRET**, **WHATSAPP_VERIFY_TOKEN** as environment variables
   instead of typing them into the page. Environment values win over saved ones and are never displayed.
5. Optional: **WHATSAPP_GRAPH_VERSION** to change the default API version for new setups.

## 1. Meta Developer app requirements
1. Go to developers.facebook.com and log in with the account that administers your Meta Business.
2. **My Apps > Create App**, type **Business**. Link it to your Meta Business portfolio.
3. The Business must be verified for production sending volumes; the API itself can be tried earlier.

## 2. Add the WhatsApp product
In the app dashboard choose **Add Product > WhatsApp > Set up**. Accept the terms and attach (or create) your
WhatsApp Business Account.

## 3. Find the WABA ID
Meta Business Suite > **WhatsApp Manager** > account tools, or the WhatsApp > **API Setup** page. It is a long number
labelled "WhatsApp Business Account ID".

## 4. Find the Phone Number ID
WhatsApp > **API Setup**. Under "From", pick your number: the **Phone Number ID** is shown below it. It is *not* the
phone number itself.

## 5. Create a permanent access token
The temporary token on API Setup expires in about a day. For real use:
1. **business.facebook.com > Business settings > Users > System users > Add**. Role: Admin.
2. Assign the app and the WhatsApp account as assets (full control).
3. **Generate token**, choose your app, pick **never expire** if offered, and tick **whatsapp_business_management** and
   **whatsapp_business_messaging**.
4. Copy the token immediately; Meta shows it once. Paste it in Growwex. Growwex shows only the last four characters afterwards.

## 6. App Secret
App dashboard > **App settings > Basic > App secret > Show**. Paste it in Growwex. It is used to prove each webhook event
really came from Meta. Without it every webhook event is rejected.

## 7. Webhook callback URL and Verify Token
1. In Growwex open **Engage > WhatsApp Cloud API**, scroll to **Webhook**, press **Copy** on the Callback URL
   (it ends in `/engage/webhook/whatsapp/` and must be `https`).
2. Choose a Verify Token: press **Generate a new verify token** (shown once, copy it) or type your own and save.
3. In Meta: WhatsApp > **Configuration > Webhook > Edit**. Paste the Callback URL and the Verify Token. Click **Verify and save**.
4. Growwex then shows **Verified by Meta**. If Meta says it failed: the token differs, the URL is not public https, or the
   Growwex server is asleep (free hosting): open the site once and retry.

> **Important:** a Meta app has *one* callback URL. If n8n receives your WhatsApp events through this app today, **do not
> switch the callback yet.** Follow `docs/WHATSAPP_WEBHOOK_FANOUT.md`: Growwex can pass every event on to n8n unchanged, but
> only after the staged migration there. Until then leave Meta pointing at n8n; Growwex simply will not receive events.

## 8. Webhook subscription fields
Under Webhook fields, **Subscribe** to **messages**. Incoming messages and sent/delivered/read/failed statuses all arrive in
that field. (Other fields such as template status updates are ignored in this phase.)

## 9. Display phone number and name
In WhatsApp Manager the number must be registered and the display name approved. Until then Meta may reject sends or show
"pending". Growwex shows the display number, verified name and quality rating after a successful test.

## 10. Test the connection
1. Save the settings, then press **Test connection** (top right).
2. Success: green **Connected** with your number and name. Failure: a red box with a plain explanation and a hint; the
   technical detail is under **Diagnostics > Recent API errors**.
3. Add your own phone under **Authorised test recipients** (international format). Only these numbers can receive tests.
4. **Send a test message**: use an already **approved** template (for a new account Meta provides `hello_world`, language
   `en_US`). Free text works only if that phone messaged you in the last 24 hours.

## 11. What Growwex will and will not do
It never sends to CRM contacts automatically, never sends in bulk in this phase, refuses templates that are not APPROVED,
and refuses free text outside the 24-hour window. Marketing messages need the customer's opt-in; that is your responsibility.

## 12. Production and security recommendations
- Use a System User token (permanent), not a personal one. Rotate it if anyone who saw it leaves.
- Keep `ENGAGE_ENCRYPTION_KEY` in the host's secret store and back it up separately from the database.
- Only give the **engage_manage** permission to people who should handle credentials.
- Re-generate the verify token or App secret if you suspect exposure (App secret: Meta lets you reset it).
- Monitor **Recent API errors** and the Meta quality rating; low quality limits messaging.
- To rotate the encryption key: set `ENGAGE_ENCRYPTION_KEY=newkey,oldkey`, re-save the token, then remove `oldkey`.

## 13. Common errors
| What you see | Likely cause and fix |
|---|---|
| 190 / "access token invalid or expired" | Token expired or revoked. Create a new System User token and save it. |
| 10, 200, "permission" | Token lacks `whatsapp_business_messaging` / `whatsapp_business_management`, or the app/account is not assigned to the System User. |
| 100 / "Unsupported get request" / "invalid parameter" | Wrong Phone Number ID or WABA ID, or the Graph version is wrong. |
| Webhook "Verify and save" fails | Verify token mismatch; URL not https/public; app secret irrelevant here. Re-copy both values. |
| Events never arrive | Not subscribed to **messages**; App secret missing or wrong in Growwex (events are rejected with 403). |
| 131030 | Recipient is not on the allowed list of a test number. Add it in Meta's API Setup. |
| 131047 | More than 24 hours since the customer wrote; use an approved template. |
| 131026 | Message undeliverable (number not on WhatsApp, or old app version). |
| 132000 / 132001 | Template variables do not match, or the template name/language does not exist. |
| 130429 / 131056 | Rate limit. Wait and retry; Growwex backs off automatically for lookups. |
Meta changes codes occasionally; the official reference is developers.facebook.com/docs/whatsapp/cloud-api/.
