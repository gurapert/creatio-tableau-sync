import os
import requests
import pandas as pd
import tableauserverclient as TSC
from flask import Flask, jsonify, request
from datetime import datetime
import tempfile

app = Flask(__name__)

# ====== КОНФІГУРАЦІЯ (задається через Environment Variables у Render) ======
CREATIO_URL      = os.environ.get("CREATIO_URL")
CLIENT_ID        = os.environ.get("CREATIO_CLIENT_ID")
CLIENT_SECRET    = os.environ.get("CREATIO_CLIENT_SECRET")
IDENTITY_URL     = os.environ.get("CREATIO_IDENTITY_URL")

TABLEAU_SERVER       = os.environ.get("TABLEAU_SERVER")
TABLEAU_SITE         = os.environ.get("TABLEAU_SITE")
TABLEAU_TOKEN_NAME   = os.environ.get("TABLEAU_TOKEN_NAME")
TABLEAU_TOKEN_SECRET = os.environ.get("TABLEAU_TOKEN_SECRET")
TABLEAU_PROJECT      = os.environ.get("TABLEAU_PROJECT", "Default")

API_KEY = os.environ.get("API_KEY")  # Секретний ключ для захисту endpoint
# ==========================================================================


def get_creatio_token():
    """Отримання OAuth 2.0 токена від Creatio."""
    response = requests.post(
        f"{IDENTITY_URL}/connect/token",
        data={
            "grant_type": "client_credentials",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    if response.status_code != 200:
        raise Exception(f"Creatio auth failed: {response.status_code} — {response.text}")
    return response.json()["access_token"]


def fetch_invoices(token):
    """Вивантаження рахунків з Creatio через OData 4."""
    url = (
        f"{CREATIO_URL}/0/odata/Invoice"
        f"?$orderby=CreatedOn desc"
        f"&$select="
        "Number,"
        "StartDate,"
        "DueDate,"
        "Amount,"
        "PaymentAmount,"
        "PrimaryAmount,"
        "PrimaryPaymentAmount,"
        "CreatedOn,"
        "ModifiedOn"
        f"&$expand="
        "Account($select=Name),"
        "Contact($select=Name),"
        "Owner($select=Name),"
        "PaymentStatus($select=Name),"
        "Currency($select=Name)"
    )

    response = requests.get(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json"
    })

    if response.status_code != 200:
        raise Exception(f"OData failed: {response.status_code} — {response.text}")

    records = response.json().get("value", [])

    invoices = []
    for r in records:
        invoices.append({
            "InvoiceNumber":        r.get("Number"),
            "StartDate":            r.get("StartDate"),
            "DueDate":              r.get("DueDate"),
            "Amount":               r.get("Amount"),
            "PaymentAmount":        r.get("PaymentAmount"),
            "PrimaryAmount":        r.get("PrimaryAmount"),
            "PrimaryPaymentAmount": r.get("PrimaryPaymentAmount"),
            "CreatedOn":            r.get("CreatedOn"),
            "ModifiedOn":           r.get("ModifiedOn"),
            "AccountName":          (r.get("Account") or {}).get("Name", ""),
            "ContactName":          (r.get("Contact") or {}).get("Name", ""),
            "OwnerName":            (r.get("Owner") or {}).get("Name", ""),
            "PaymentStatus":        (r.get("PaymentStatus") or {}).get("Name", ""),
            "Currency":             (r.get("Currency") or {}).get("Name", ""),
        })

    return invoices


def save_csv(invoices):
    """Збереження у тимчасовий CSV."""
    df = pd.DataFrame(invoices)
    for col in ["StartDate", "DueDate", "CreatedOn", "ModifiedOn"]:
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors="coerce")

    filepath = os.path.join(tempfile.gettempdir(), "invoices_latest.csv")
    df.to_csv(filepath, index=False, encoding="utf-8-sig")
    return filepath


def publish_to_tableau(csv_path):
    """Публікація CSV в Tableau Cloud."""
    tableau_auth = TSC.PersonalAccessTokenAuth(
        TABLEAU_TOKEN_NAME,
        TABLEAU_TOKEN_SECRET,
        site_id=TABLEAU_SITE
    )
    server = TSC.Server(TABLEAU_SERVER, use_server_version=True)

    with server.auth.sign_in(tableau_auth):
        all_projects, _ = server.projects.get()
        project = next(
            (p for p in all_projects if p.name == TABLEAU_PROJECT),
            None
        )
        if not project:
            raise Exception(f"Project '{TABLEAU_PROJECT}' not found")

        datasource = TSC.DatasourceItem(project.id, name="Creatio Invoices")
        datasource = server.datasources.publish(
            datasource,
            csv_path,
            mode=TSC.Server.PublishMode.Overwrite
        )
        return datasource.id


@app.route("/sync", methods=["POST"])
def sync():
    """Основний endpoint — синхронізація Creatio → Tableau."""
    # Перевірка API ключа
    auth_header = request.headers.get("Authorization", "")
    api_key_param = request.args.get("key", "")

    if auth_header != f"Bearer {API_KEY}" and api_key_param != API_KEY:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    try:
        started = datetime.now()

        # 1. Отримати дані з Creatio
        token = get_creatio_token()
        invoices = fetch_invoices(token)

        # 2. Зберегти CSV
        csv_path = save_csv(invoices)

        # 3. Опублікувати в Tableau Cloud
        ds_id = publish_to_tableau(csv_path)

        # 4. Очистити тимчасовий файл
        os.remove(csv_path)

        duration = (datetime.now() - started).total_seconds()

        return jsonify({
            "status": "success",
            "invoices_count": len(invoices),
            "tableau_datasource_id": ds_id,
            "duration_seconds": round(duration, 1)
        })

    except Exception as e:
        return jsonify({
            "status": "error",
            "message": str(e)
        }), 500


@app.route("/health", methods=["GET"])
def health():
    """Health check endpoint."""
    return jsonify({"status": "ok", "timestamp": datetime.now().isoformat()})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
