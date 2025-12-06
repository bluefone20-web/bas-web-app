from flask import Flask, request, send_file, render_template_string, redirect, url_for, session
import pandas as pd
from io import BytesIO
from authlib.integrations.flask_client import OAuth
import os
from functools import wraps

app = Flask(__name__)

# ===================== 기본 설정 ===================== #

# 실제 서비스에서는 환경변수로 관리 (Render에서 설정할 예정)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "CHANGE_THIS_SECRET_KEY")

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "YOUR_GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "YOUR_GOOGLE_CLIENT_SECRET")

oauth = OAuth(app)

oauth.register(
    name="google",
    client_id=GOOGLE_CLIENT_ID,
    client_secret=GOOGLE_CLIENT_SECRET,
    access_token_url="https://oauth2.googleapis.com/token",
    authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
    api_base_url="https://www.googleapis.com/oauth2/v2/",
    client_kwargs={
        "scope": "openid email profile"
    },
)

# 세션 쿠키 보안 옵션
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

# HTTPS 환경(Render 등)에서는 아래 ENV를 써서 SECURE 옵션 On 가능
if os.environ.get("ENV") == "production":
    app.config["SESSION_COOKIE_SECURE"] = True


# ===================== HTML 템플릿 ===================== #

LOGIN_HTML = """
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Login – CSV Auto Classifier</title>
</head>
<body style="font-family:Arial; padding:24px;">
  <h2>🔐 Login</h2>
  <p>아래 버튼을 눌러 Google 계정으로 로그인하세요.</p>
  <p>
    <a href="{{ url_for('login_google') }}">🔵 Login with Google</a>
  </p>
</body>
</html>
"""

UPLOAD_HTML = """
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>CSV Auto Classifier</title>
</head>
<body style="font-family:Arial; padding:24px;">
<h2>📄 CSV Auto Classifier</h2>
<p>
  Logged in as: <b>{{ user_email }}</b>
  &nbsp;|&nbsp;
  <a href="{{ url_for('logout') }}">Logout</a>
</p>
<hr>
<ul>
  <li>Retail First → <b>RENT FEE</b></li>
  <li>7-Eleven ≤ 20 → <b>STAFF AMENITIES</b>, 그 외 → <b>PETROL</b></li>
  <li>Tyro fee / Tyro* → <b>pos fee</b></li>
  <li>Tyro settlement → <b>SALES</b></li>
  <li>Wage / Wages / Salary → <b>wage</b></li>
  <li>Tax 관련 → <b>tax</b> (소문자)</li>
  <li>Mortgage / Hanaro / Pizza / Mycar / Coles → <b>DIRECTOR LOAN</b></li>
  <li>McDonald / KFC / Subway / San Churro → <b>NeedsReview = YES</b></li>
</ul>
<form method="post" enctype="multipart/form-data" autocomplete="off">
  <input type="file" name="file" required autocomplete="off">
  <button type="submit">Upload & Convert</button>
</form>
<hr>
</body>
</html>
"""


# ===================== 분류 룰 정의 ===================== #

AMBIGUOUS_KEYWORDS = [s.lower() for s in ["mcdonald", "san churro", "kfc", "subway"]]

CATEGORY_RULES = [
    {"kw": ["petrol", "bp", "caltex", "shell", "coles express"], "cat": "PETROL"},
    {"kw": ["afterpay"], "cat": "AFTERPAY FEE"},
    {"kw": ["goods for sale", "inventory", "stock", "crazy parts"], "cat": "GOODS FOR SALE"},
    {"kw": ["internet", "tpg", "telstra", "vodafone", "optus"], "cat": "INTERNET"},
    {"kw": ["communication", "mobile", "phone", "belong"], "cat": "COMMUNICATION"},
    {"kw": ["bunnings", "kmart", "officeworks", "big w"], "cat": "SHOP SUPPLIES"},
    {"kw": ["toiletries", "toilet paper", "handwash"], "cat": "STAFF AMENITIES"},
    {"kw": ["insurance"], "cat": "INSURANCE"},
    {"kw": ["mortgage", "hanaro", "pizza", "mycar", "coles"], "cat": "DIRECTOR LOAN"},
    {"kw": ["arlo"], "cat": "CCTV FEE"},
    {"kw": ["sales", "settlement"], "cat": "SALES"},
]


# ===================== CSV 로딩 ===================== #

def load_csv(file_storage) -> pd.DataFrame:
    # 디스크에 저장하지 않고 메모리에서 바로 처리
    df_raw = pd.read_csv(file_storage, sep=None, engine="python", header=None)
    df = pd.DataFrame()
    df["Date"] = df_raw[0]
    df["Amount"] = pd.to_numeric(df_raw[1], errors="coerce")
    if len(df_raw.columns) >= 3:
        df["Description"] = df_raw[2].astype(str)
    else:
        df["Description"] = df_raw[1].astype(str)
    df = df.dropna(subset=["Amount"])
    del df_raw
    return df


# ===================== 분류 로직 ===================== #

def is_ambiguous(description: str) -> bool:
    d = (description or "").lower()
    return any(k in d for k in AMBIGUOUS_KEYWORDS)


def detect_category(description: str, amount: float) -> str:
    d = (description or "").lower()

    if "retail first" in d:
        return "RENT FEE"

    if "tyro settlement" in d:
        return "SALES"

    if "tyro fee" in d or ("tyro" in d and "settlement" not in d):
        return "pos fee"

    if "wage" in d or "wages" in d or "salary" in d or "staff pay" in d:
        return "wage"

    if " tax " in f" {d} " or "tax office" in d or "ato payment" in d or "tax payment" in d:
        return "tax"

    if "7-eleven" in d or "7 eleven" in d:
        try:
            amt = float(amount)
        except Exception:
            amt = 0
        return "STAFF AMENITIES" if abs(amt) <= 20 else "PETROL"

    for rule in CATEGORY_RULES:
        for kw in rule["kw"]:
            if kw in d:
                return rule["cat"]

    return ""


# ===================== 로그인 헬퍼 ===================== #

def current_user():
    return session.get("user")


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return wrapper


# ===================== 라우트 ===================== #

@app.route("/login")
def login():
    if current_user():
        return redirect(url_for("index"))
    return render_template_string(LOGIN_HTML)


@app.route("/login/google")
def login_google():
    redirect_uri = url_for("auth_google", _external=True)
    return oauth.google.authorize_redirect(redirect_uri)


@app.route("/auth/google")
def auth_google():
    token = oauth.google.authorize_access_token()
    user_info = oauth.google.get("userinfo").json()
    session["user"] = {
        "email": user_info.get("email"),
        "name": user_info.get("name"),
        "picture": user_info.get("picture"),
    }
    return redirect(url_for("index"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/", methods=["GET", "POST"])
@login_required
def index():
    user = current_user()

    if request.method == "GET":
        return render_template_string(UPLOAD_HTML, user_email=user["email"])

    file = request.files.get("file")
    if not file:
        return "파일이 업로드되지 않았습니다."

    df = load_csv(file)

    categories = []
    reviews = []

    for desc, amt in zip(df["Description"], df["Amount"]):
        if is_ambiguous(desc):
            categories.append("")
            reviews.append("YES")
        else:
            cat = detect_category(desc, amt)
            categories.append(cat)
            reviews.append("")

    df["Category"] = categories
    df["NeedsReview"] = reviews

    df_out = df[["Date", "Amount", "Description", "Category", "NeedsReview"]]

    # 엑셀 생성 (메모리 상에서만)
    output = BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        df_out.to_excel(writer, index=False)
        sheet = writer.sheets["Sheet1"]
        sheet.autofilter(0, 0, len(df_out), 4)

    del df, df_out

    output.seek(0)
    resp = send_file(
        output,
        as_attachment=True,
        download_name="classified_output.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    # 캐시 방지
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"

    # 업로드 후 1초 뒤 페이지 리셋
    resp.headers["Refresh"] = "1; url=/"

    return resp


if __name__ == "__main__":
    # 로컬 개발용 실행 (Render에서는 gunicorn이 app:app 을 사용)
    app.run(host="0.0.0.0", port=5000, debug=True)
