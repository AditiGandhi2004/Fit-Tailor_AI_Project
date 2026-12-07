# FitTailor AI — upgraded end-to-end prototype

A Flask + SQLite made-to-measure fashion prototype with photo-assisted measurement estimation, customer ordering, tailor assignment, order workflow, Razorpay payments, Shiprocket shipping, Gemini chat, and security controls.

> **Prototype / safety note:** Photo-derived measurements are experimental estimates from a single front-view silhouette and supplied height. The width-to-circumference conversion is approximate and can be materially wrong due to clothing, pose, camera perspective, lighting, segmentation and individual body shape. Never cut fabric from these estimates without a tape-measure check and tailor approval. This is not a production-certified sizing system. Payment and shipping require your own provider accounts and credentials. The included security controls are a strong development baseline, not a substitute for a professional production security review.

## 1. Requirements

- Windows 10/11
- Python 3.10 or 3.11 recommended (OpenCV wheels may lag the newest Python release)
- VS Code
- Internet connection for optional Gemini, Razorpay checkout, Shiprocket API and remote product photos

## 2. Install and run on Windows

Open this folder in VS Code, then open **Terminal → New Terminal**.

```powershell
python --version
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

If PowerShell blocks activation:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\venv\Scripts\Activate.ps1
```

Copy `.env.example` to `.env` and set a long random `FLASK_SECRET_KEY`. For example, generate one with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Run the app:

```powershell
python app.py
```

Open http://127.0.0.1:5000.

## 3. Create the first administrator

Keep the Flask app stopped. In the activated terminal run:

```powershell
flask --app app create-admin
```

Enter the admin name, email and a unique password of at least 12 characters. Start the app again with `python app.py`, sign in using that admin account, and open **Admin**. The admin can create tailor accounts with temporary passwords of at least 12 characters. Tailors sign in at `/login` and see their assigned work at `/tailor`.

Do not hardcode or share the admin password in source control. Give tailor credentials to each tailor through a secure channel and ask them to change their password (a self-service password-change screen is not included in this prototype).

## 4. Feature walkthrough

### Customer shopping and measurements

1. Register a customer account.
2. Select a sample dress and colour/fit preference.
3. Choose manual measurements or the experimental photo-estimation option.
4. For manual entry, enter bust, waist and hips in centimetres; optional height, shoulder, sleeve and garment length can also be supplied.
5. For photo estimation, upload a full-body front-facing JPG/PNG/WebP photo against a plain background and enter known height (120–220 cm). If OpenCV cannot isolate the person, use manual measurements instead.
6. Read and confirm the estimate warning. Submit the order.

Photo estimation is an OpenCV GrabCut silhouette demo. It estimates body widths at approximate bust/waist/hip vertical positions, calibrates pixels using the supplied height, and applies a rough width-to-circumference factor. It is not a trained body-measurement model, has no validated accuracy metrics and should not be represented as an accurate automated tailoring measurement system.

### Tailor assignment and customisation

1. Admin signs in and opens `/admin`.
2. Create tailor accounts in the Tailor Accounts section.
3. Assign a tailor to an order, set the status and add production notes.
4. Tailor signs in and opens `/tailor` to view assigned orders, customer measurements, fit preference and customisation instructions.
5. Tailor updates progress through Ready for Tailoring → Tailoring → Quality Check → Ready to Ship.
6. Customers can see their own order status at **My orders**.

### Razorpay payments

1. Create a Razorpay account and use **test mode** keys first.
2. Add `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` to `.env`.
3. Restart the Flask app.
4. Open a customer order and click Pay. The server creates a Razorpay order; the browser opens hosted checkout; the server verifies the HMAC signature before marking the order Paid.

Do not mark an order paid based on a browser callback alone. This implementation verifies the signature server-side. Before launch, add Razorpay webhooks, idempotency handling, reconciliation, refunds and appropriate tax/invoice handling. Do not use live keys until the integration has been reviewed and tested.

### Shiprocket shipping

1. Configure an active Shiprocket account and pickup location.
2. Add `SHIPROCKET_EMAIL`, `SHIPROCKET_PASSWORD` and `SHIPROCKET_PICKUP_LOCATION` to `.env`.
3. Admin opens an order's **Create Shiprocket shipment** panel and enters the recipient's address and phone.
4. The server obtains an API token and requests an adhoc shipment. A returned shipment ID is saved on the order.

Test with a Shiprocket test/sandbox environment if your account provides one. Confirm the account's current API requirements, pickup-location name, serviceability, parcel dimensions, weight and COD/prepaid rules. The demo uses placeholder parcel dimensions/weight and does not yet fetch live tracking events or generate labels/AWBs automatically.

### Gemini assistant

Add `GEMINI_API_KEY` to `.env` to enable the chat widget. Without a key, the widget provides a basic fallback message. You can change the model with `GEMINI_MODEL` if your account supports a different model.

## 5. Photo privacy and encryption

- Photo upload uses a server endpoint for experimental analysis. The raw image is held in memory for processing and is not written as a plaintext file.
- The original photo is encrypted at rest with Fernet before being written to `data/encrypted_photos/`.
- A local encryption key is generated at `data/.photo_key` if `PHOTO_ENCRYPTION_KEY` is not supplied. Keep this key backed up securely; losing it makes stored photos unrecoverable. Do not commit it to Git.
- Only the customer who owns the order, an administrator, or the tailor assigned to the order can access the photo download route.
- Use HTTPS in deployment. Localhost development does not encrypt network traffic. The browser-to-server upload and admin/tailor download must be served over HTTPS in production.
- Obtain explicit informed consent before collecting body photos. Define a retention/deletion schedule and provide a deletion workflow before public launch.

## 6. Security controls included

- Password hashing using Werkzeug's secure password hashing functions
- Role-based access for customer, admin and tailor routes
- Session cookies configured HttpOnly and SameSite=Lax; `COOKIE_SECURE=1` for HTTPS deployment
- CSRF token validation on state-changing form and JSON requests
- Login/registration/chat rate limits (in-memory limiter by default)
- Request size limits and basic upload type/size checks
- Fernet encryption at rest for stored body photos
- Server-side Razorpay signature verification
- Security response headers and no-store on private order/admin pages
- Parameterised SQLite queries and server-side role/ownership checks

## 7. Before production deployment

This prototype is not yet production-ready. At minimum:

1. Deploy behind HTTPS and set `COOKIE_SECURE=1`; use a managed secret store for Flask, payment, shipping and photo-encryption secrets.
2. Replace SQLite with PostgreSQL or another managed database, add migrations, backups and tested restore procedures.
3. Use Redis-backed Flask-Limiter storage, centralised logs, monitoring and alerting.
4. Add MFA for admin/tailor, password reset/change, account lockout controls, audit logs and session revocation.
5. Add Razorpay webhooks, payment reconciliation/refunds, and Shiprocket tracking webhooks, label/AWB generation and shipment cancellation.
6. Validate photo measurement against a diverse consented dataset, measure error by body region, add multi-view capture and confidence gating, and commission a qualified tailoring/vision review. Keep manual measurement and tailor sign-off mandatory until validated.
7. Add data retention/deletion tooling, consent records, privacy notice, access audit and incident response plan.
8. Conduct dependency scanning, SAST/DAST, penetration testing and legal/privacy review before handling real customer data.

## 8. Useful URLs

- Customer storefront: `/`
- Sign up: `/register`
- Sign in: `/login`
- Customer orders: `/my-orders`
- Admin dashboard: `/admin`
- Tailor workspace: `/tailor`

## 9. Troubleshooting

- **`python` not found:** install Python and enable Add Python to PATH.
- **OpenCV install fails:** use Python 3.10 or 3.11 in a fresh virtual environment, then reinstall requirements.
- **Photo estimate fails:** use a high-resolution full-body front photo, plain background, good lighting and fitted clothing; otherwise enter measurements manually.
- **Payment says not configured:** add Razorpay test keys to `.env` and restart the server.
- **Shipping says not configured:** add Shiprocket credentials and a valid pickup location to `.env`.
- **Admin page redirects/403:** create an admin using `flask --app app create-admin`, then sign in with that account.
- **Stored photos cannot be decrypted after moving the project:** restore the original `data/.photo_key` or configure the same `PHOTO_ENCRYPTION_KEY`.

## Project structure

```text
fittailor_ai/
├── app.py
├── requirements.txt
├── .env.example
├── .gitignore
├── README.md
├── data/                     # local database, key and encrypted photos (not committed)
├── static/style.css
└── templates/
    ├── base.html
    ├── index.html
    ├── auth.html
    ├── orders.html
    ├── order.html
    ├── admin.html
    ├── tailor.html
    └── error.html
```
