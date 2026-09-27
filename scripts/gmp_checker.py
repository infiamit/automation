import requests
import json
from utils.email_sender import send_email
import os
import re
import uuid
from html import unescape
import sys
import time
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from dotenv import load_dotenv

# Ensure console supports utf-8 characters on Windows
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
if sys.stderr.encoding and sys.stderr.encoding.lower() != 'utf-8':
    try:
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

load_dotenv()

IST = timezone(timedelta(hours=5, minutes=30), name="IST")

def get_ist_now():
    return datetime.now(IST)

def get_ist_today():
    return datetime.now(IST).date()

GMP_API_URL = "https://webnodejs.investorgain.com/cloud/v2/report/data-read/331/1/7/2026/2026-27/0/all?search=&v=22-18"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.google.com/",
    "Origin": "https://www.google.com"
}

def fetch_gmp_data():
    resp = requests.get(GMP_API_URL, headers=HEADERS, timeout=60)
    content_type = resp.headers.get("Content-Type", "").lower()

    if "json" not in content_type:
        print("⚠️ Server did NOT return JSON. Dumping first 300 chars:")
        print(resp.text[:300])
        raise ValueError("Blocked or unexpected response returned")

    try:
        data = resp.json()
    except json.JSONDecodeError:
        print("⚠️ JSON decode failed — likely blocked. Dumping first 300 chars:")
        print(resp.text[:300])
        raise

    return data.get("reportTableData", [])

def parse_close_date_iso(close_str_iso):
    try:
        return datetime.strptime(close_str_iso, "%Y-%m-%d").date()
    except Exception:
        return None

def extract_gmp_info(gmp_raw, gmp_calc_str=None):
    """Extracts absolute GMP value, percentage, and trend range."""
    gmp_raw_clean = unescape(gmp_raw or "")
    
    gmp_pct = 0.0
    if gmp_calc_str:
        try:
            gmp_pct = float(gmp_calc_str)
        except ValueError:
            pass
    if gmp_pct == 0.0 and gmp_raw_clean:
        match = re.search(r'\(([\d\.]+)%\)', gmp_raw_clean)
        if match:
            try:
                gmp_pct = float(match.group(1))
            except ValueError:
                pass
                
    gmp_abs = 0.0
    match_abs = re.search(r'<b>([\d\.-]+)</b>', gmp_raw_clean)
    if match_abs and match_abs.group(1) != "--":
        try:
            gmp_abs = float(match_abs.group(1))
        except ValueError:
            pass
            
    trend = ""
    match_trend = re.search(r'color: #007BFF;[^>]*><b>(.*?)</b>', gmp_raw_clean)
    if match_trend:
        trend = match_trend.group(1).strip()
        
    return gmp_abs, gmp_pct, trend

def parse_rating(rating_html):
    if not rating_html:
        return "-"
    count = rating_html.count("&#128293;")
    if count > 0:
        return "🔥" * count
    clean = unescape(re.sub(r'<.*?>', '', rating_html)).strip()
    return clean if clean else "-"

def parse_anchor(anchor_html):
    if "✅" in anchor_html:
        return "✅ Yes"
    elif "❌" in anchor_html:
        return "❌ No"
    return "-"

def get_status_tag(srt_open, srt_close):
    today = get_ist_today()
    open_date = parse_close_date_iso(srt_open)
    close_date = parse_close_date_iso(srt_close)
    
    if open_date and close_date:
        if open_date <= today <= close_date:
            if today == close_date:
                return '<span style="background-color: #dc3545; color: #ffffff; padding: 2px 7px; border-radius: 10px; font-size: 10px; font-weight: bold;">🔴 CLOSING TODAY</span>'
            return '<span style="background-color: #16a34a; color: #ffffff; padding: 2px 7px; border-radius: 10px; font-size: 10px; font-weight: bold;">🟢 OPEN NOW</span>'
        elif today < open_date:
            return '<span style="background-color: #f59e0b; color: #ffffff; padding: 2px 7px; border-radius: 10px; font-size: 10px; font-weight: bold;">🟡 UPCOMING</span>'
    return '<span style="background-color: #64748b; color: #ffffff; padding: 2px 7px; border-radius: 10px; font-size: 10px; font-weight: bold;">⚪ CLOSED</span>'

def get_ipo_sort_key(ipo):
    """
    Sort order:
    1. Currently Open / Closing Today first (rank 0), sorted by nearest closing date ascending (~Srt_Close).
    2. Upcoming IPOs next (rank 1), sorted by nearest opening date ascending (~Srt_Open).
    3. Tie-breaker: Highest GMP % descending, then highest profit per lot descending.
    """
    today = get_ist_today()
    open_date = parse_close_date_iso(ipo.get("~Srt_Open", "")) or datetime.max.date()
    close_date = parse_close_date_iso(ipo.get("~Srt_Close", "")) or datetime.max.date()
    
    gmp_raw = ipo.get("GMP", "")
    gmp_calc = ipo.get("~gmp_percent_calc", "")
    gmp_abs, gmp_pct, _ = extract_gmp_info(gmp_raw, gmp_calc)
    
    lot_str = ipo.get("Lot", "")
    est_profit = 0.0
    try:
        lot_num = int(lot_str)
        if gmp_abs > 0 and lot_num > 0:
            est_profit = gmp_abs * lot_num
    except ValueError:
        pass
        
    if open_date <= today <= close_date:
        # Priority 0: Currently open, nearest close date first
        return (0, close_date, -gmp_pct, -est_profit)
    elif today < open_date:
        # Priority 1: Upcoming, nearest open date first
        return (1, open_date, close_date, -gmp_pct, -est_profit)
    else:
        # Priority 2: Closed
        return (2, close_date, -gmp_pct, -est_profit)

def filter_ipos(ipos):
    filtered = []
    today = get_ist_today()

    for ipo in ipos:
        category = ipo.get("~IPO_Category", "")
        gmp_raw = ipo.get("GMP", "")
        gmp_calc = ipo.get("~gmp_percent_calc", "")
        _, gmp_pct, _ = extract_gmp_info(gmp_raw, gmp_calc) 
        close_date = parse_close_date_iso(ipo.get("~Srt_Close", ""))
        
        if not close_date or close_date < today:
            continue

        if category == "SME" and gmp_pct >= 60:
            filtered.append(ipo)
        elif category == "IPO" and gmp_pct >= 18:
            filtered.append(ipo)

    # Sort filtered IPOs
    filtered.sort(key=get_ipo_sort_key)

    return filtered

def fetch_gmp_trend(ipo):
    """
    Extracts day-wise historical GMP data from the InvestorGain Next.js stream.
    Returns a dictionary with chronological progression, percentage change,
    direction, and styled badge.
    """
    folder = ipo.get("~urlrewrite_folder_name", "")
    if not folder:
        return None

    url = f"https://www.investorgain.com{folder}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=10)
        chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', resp.text, re.DOTALL)
        full_text = "".join(chunks).replace('\\"', '"').replace('\\\\', '\\')

        idx = full_text.find('"gmpData":')
        if idx == -1:
            return None
        end_idx = full_text.find('],"ipoChartData":', idx)
        if end_idx == -1:
            end_idx = full_text.find('],', idx)
        gmp_json_str = full_text[idx + len('"gmpData":'):end_idx + 1]
        gmp_items = json.loads(gmp_json_str)

        if not gmp_items:
            return None

        # gmpData is newest first -> reverse to chronological (oldest to newest)
        chronological = list(reversed(gmp_items))
        recent = chronological[-5:]  # Keep up to last 5 sessions

        values = []
        for item in recent:
            try:
                val = float(item.get("gmp", 0))
                values.append(val)
            except (ValueError, TypeError):
                pass

        if len(values) < 2:
            return None

        start_val = values[0]
        curr_val = values[-1]

        pct_change = 0.0
        if start_val > 0:
            pct_change = ((curr_val - start_val) / start_val) * 100

        # Progression string e.g. "₹40 ➔ ₹55 ➔ ₹58 ➔ ₹68"
        progression = " ➔ ".join(f"₹{int(v)}" if v.is_integer() else f"₹{v:.1f}" for v in values)

        if pct_change > 5:
            trend_badge = f'<span style="color: #16a34a; font-weight: 700;">📈 +{pct_change:.0f}%</span>'
            direction = "Surging"
        elif pct_change < -5:
            trend_badge = f'<span style="color: #dc2626; font-weight: 700;">📉 {pct_change:.0f}%</span>'
            direction = "Falling"
        else:
            trend_badge = f'<span style="color: #64748b; font-weight: 700;">➡️ {pct_change:+.0f}%</span>'
            direction = "Steady"

        summary = f"{direction} ({pct_change:+.0f}% over last {len(values)} sessions: {progression})"

        return {
            "progression": progression,
            "pct_change": pct_change,
            "direction": direction,
            "trend_badge": trend_badge,
            "summary": summary,
            "days_count": len(values)
        }
    except Exception:
        return None

def enrich_ipos_with_trends(ipos):
    """
    Fetches day-wise GMP trends for all filtered IPOs in parallel.
    Fast execution (~1 second) via ThreadPoolExecutor.
    """
    if not ipos:
        return

    print(f"📊 Fetching day-wise GMP trends for {len(ipos)} IPO(s)...")
    with ThreadPoolExecutor(max_workers=min(6, len(ipos))) as executor:
        future_to_ipo = {
            executor.submit(fetch_gmp_trend, ipo): ipo
            for ipo in ipos
        }
        for future in as_completed(future_to_ipo):
            ipo = future_to_ipo[future]
            try:
                trend = future.result()
                if trend:
                    ipo["gmp_trend"] = trend
            except Exception:
                pass

def fetch_ipo_rhp_context(ipo):
    """
    Fetches official RHP filing tables (issue structure, objectives, financials, KPIs, peer comparison)
    directly from InvestorGain's IPO detail page.
    """
    folder = ipo.get("~urlrewrite_folder_name", "")
    if not folder:
        return ""
    ipo_url_path = folder.replace("/gmp/", "/ipo/")
    url = f"https://www.investorgain.com{ipo_url_path}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=12)
        if resp.status_code == 200:
            tables = re.findall(r'<table[^>]*>(.*?)</table>', resp.text, re.DOTALL)
            clean_tables = []
            for t in tables:
                text = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', t)).strip()
                if any(k in text for k in ["Fresh Issue", "Issue Objects", "Total Income", "Borrowing", "ROE", "ROCE", "Pre IPO", "Post IPO"]):
                    clean_tables.append(text)
            if clean_tables:
                return "\n\n".join(clean_tables)
    except Exception:
        pass
    return ""

def filter_normal_dilution_flags(flags):
    """
    Removes false-positive flags that treat standard, legally mandated post-IPO promoter
    holding reduction (SEBI 75% max cap / MPS) as a negative point.
    Preserves genuine governance concerns (e.g. pledges, complete exit, <25% skin-in-the-game,
    100% OFS cash-out, or regulatory litigations).
    """
    if not flags:
        return flags

    real_concerns = [
        "pledg", "litigat", "fraud", "court", "sebi", "dispute", "defaulter",
        "investigat", "penalty", "exit", "skin in the game", "negligible",
        "token", "below 20%", "below 25%", "below 30%", "100% ofs", "purely ofs",
        "unrelated", "siphoning", "related party", "criminal"
    ]

    dilution_patterns = [
        r"promoter\s+(?:holding|stake|shareholding)\s+(?:will\s+)?(?:reduce|decrease|fall|dilut|drop)",
        r"(?:dilution|reduction)\s+(?:of|in)\s+promoter\s+(?:holding|stake|shareholding)",
        r"post-?(?:ipo|issue)\s+promoter\s+(?:holding|stake)\s+(?:dilution|reduction|decrease|drop)",
        r"pre-?ipo\s+promoter\s+holding\s+.*?\s+dilut",
        r"share\s+dilution\s+post-?(?:ipo|issue)",
        r"promoter\s+(?:stake\s+)?dilution",
    ]

    def is_benign_dilution(line):
        low = str(line).lower()
        if any(c in low for c in real_concerns):
            return False
        return any(re.search(pat, low) for pat in dilution_patterns)

    if isinstance(flags, list):
        cleaned = [f for f in flags if not is_benign_dilution(f)]
        return cleaned if cleaned else ["No abnormal promoter exit or governance red flags noted."]
    elif isinstance(flags, str):
        lines = flags.split("\n")
        cleaned = [l for l in lines if not is_benign_dilution(l)]
        non_empty = [c for c in cleaned if c.strip()]
        return "\n".join(cleaned) if non_empty else "No abnormal promoter exit or governance red flags noted."
    elif isinstance(flags, dict):
        cleaned_dict = {}
        for k, v in flags.items():
            if not is_benign_dilution(f"{k} {v}"):
                cleaned_dict[k] = v
        return cleaned_dict if cleaned_dict else {"governance": "No abnormal promoter exit or governance red flags noted."}
    return flags

def filter_normal_dilution_from_text(text):
    """
    Cleans incidental mentions of routine promoter dilution from call_reason text,
    unless genuine red flags (pledges, litigation) are present.
    """
    if not text or not isinstance(text, str):
        return text
    real_concerns = [
        "pledg", "litigat", "fraud", "court", "sebi", "dispute", "defaulter",
        "investigat", "penalty", "exit", "skin in the game", "negligible",
        "token", "below 20%", "below 25%", "below 30%", "100% ofs", "purely ofs",
        "unrelated", "siphoning", "related party", "criminal"
    ]
    if any(c in text.lower() for c in real_concerns):
        return text
    cleaned = re.sub(
        r"(?:,\s*)?(?:and\s+)?(?:significant\s+|post-ipo\s+|high\s+|routine\s+|normal\s+)?(?:promoter\s+(?:holding|stake|shareholding)\s+(?:reduction|dilution|decrease)|share\s+dilution\s+post-?ipo)[,\s]*",
        " ",
        text,
        flags=re.IGNORECASE
    ).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\s+\.", ".", cleaned)
    cleaned = re.sub(r",\s*\.", ".", cleaned)
    cleaned = re.sub(r"\band\s*\.", ".", cleaned)
    return cleaned if len(cleaned) > 5 else text

def fetch_ai_forensic_analysis(ipo, api_key, model="gemini-3.5-flash-lite", max_retries=2):
    """
    Fetches forensic insights using Gemini with live RHP financial filing tables and GMP momentum.
    Focuses strictly on forensic audits and genuine red flags:
    - Promoter integrity, skin-in-the-game vs aggressive exit (excluding standard MPS dilution), objects of issue (OFS vs Fresh, debt repayment vs expansion)
    - 3-year trend in Borrowings/Debt vs PAT growth, EBITDA margin, and cash generation
    - Valuation vs listed peers (P/E, P/BV)
    - Day-wise GMP velocity (surging vs cooling falling knife)
    - Final Call: "APPLY" or "DO MORE RESEARCH"
    Handles rate limits (HTTP 429) gracefully with exponential backoff.
    """
    if not api_key:
        return None

    name = ipo.get("~ipo_name") or unescape(re.sub(r"<.*?>", "", ipo.get("Name", "")))
    price = ipo.get("Price (₹)") or ipo.get("Price", "") or "-"
    pe = str(ipo.get("~P/E", "") or "-").strip()
    size = unescape(ipo.get("IPO Size", "") or "-")
    gmp_raw = ipo.get("GMP", "")
    gmp_calc = ipo.get("~gmp_percent_calc", "")
    _, gmp_pct, _ = extract_gmp_info(gmp_raw, gmp_calc)

    # Normalize model name (remove 'models/' prefix if provided)
    clean_model = model.strip()
    if clean_model.startswith("models/"):
        clean_model = clean_model.replace("models/", "")

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent?key={api_key}"
    headers = {"Content-Type": "application/json"}

    # Fetch live RHP financial tables
    rhp_context = fetch_ipo_rhp_context(ipo)
    if rhp_context:
        context_block = f"""Official RHP Filing Tables & Financials:\n{rhp_context}"""
    else:
        context_block = f"""High Level Metrics:\nPrice: ₹{price}, P/E: {pe}, Issue Size: {size}, Anchor: {ipo.get('Anchor', '-')}, Subscription: {ipo.get('Sub', '-')}"""

    gmp_trend = ipo.get("gmp_trend")
    trend_context = f"\nRecent 5-Day GMP Momentum: {gmp_trend['summary']}" if gmp_trend else ""

    prompt = f"""You are a SEBI forensic auditor and equity research specialist investigating Indian Mainboard IPOs.
Conduct an objective forensic review for: "{name} IPO" (Current GMP: ~{gmp_pct:.1f}%).{trend_context}

{context_block}

Analyze the data with a strict forensic lens:
1. Forensic & Governance: Promoter background/integrity, issue structure (OFS vs Fresh), and use of proceeds (debt repayment vs capex/expansion).
   ⚠️ CRITICAL REGULATORY & MARKET CONTEXT ON PROMOTER HOLDING:
   - In India, SEBI Minimum Public Shareholding (MPS) regulations legally cap post-listing promoter holding at 75% (minimum 25% public float required).
   - Any IPO (whether via Fresh Issue dilution or Offer for Sale) mathematically and legally MUST reduce the promoter holding percentage.
   - Standard post-IPO promoter stake reduction or routine issue dilution is completely normal, expected, and legally mandated. NEVER treat normal promoter dilution or stake decrease as a negative point, risk, or red flag.
   - ONLY highlight promoter holding if there is a genuine governance concern, such as:
     * Promoters dumping stake leaving negligible skin-in-the-game (e.g. post-issue holding falling below 25-30% or near-total promoter exit).
     * High promoter share pledging (>15-20%).
     * 100% OFS exit with ₹0 fresh growth capital entering the company.
     * SEBI regulatory debarment, fraud, or material litigations against promoters.
2. Financial Health: 3-year trend in Borrowings/Debt vs PAT growth, EBITDA margin, and cash generation.
3. Valuation & Peers: Pre/Post IPO P/E, Price to Book, and comparison with industry peers.
4. Trend & Demand Velocity: Factor in recent GMP momentum ({gmp_trend['summary'] if gmp_trend else 'N/A'}) — is grey market demand accelerating, steady, or is it a cooling falling knife?
5. Final Call: Make an unequivocal call for an investor evaluating listing gain vs fundamental risk: either "APPLY" or "DO MORE RESEARCH" with a sharp, 1-sentence verdict. (DO NOT cite routine promoter dilution as a negative factor).

Return pure JSON with this exact structure:
{{
  "call": "APPLY" or "DO MORE RESEARCH",
  "call_reason": "One concise sentence giving the core reason for the call.",
  "forensic_flags": "2-3 concise bullet points on governance, OFS vs Fresh balance, debt repayment objects, or genuine red flags (DO NOT list normal promoter stake dilution as a negative).",
  "financial_check": "2 concise bullet points on debt trend, borrowing increase, and profit trajectory.",
  "valuation_peer_comparison": "1-2 concise sentences analyzing post-IPO P/E and valuation reasonableness."
}}"""

    payload = {
        "contents": [
            {
                "parts": [{"text": prompt}]
            }
        ],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.2
        }
    }

    for attempt in range(1, max_retries + 1):
        try:
            print(f"🤖 Running AI forensic audit for '{name}' using '{clean_model}' (attempt {attempt}/{max_retries})...")
            resp = requests.post(url, headers=headers, json=payload, timeout=30)

            # Handle rate limits (429) with backoff
            if resp.status_code == 429:
                wait_time = attempt * 5
                print(f"⏳ Rate limit hit (429) for '{clean_model}'. Backing off {wait_time}s before retry...")
                time.sleep(wait_time)
                continue

            if resp.status_code != 200:
                print(f"⚠️ Gemini API error ({resp.status_code}): {resp.text[:250]}")
                return None

            res_json = resp.json()
            candidates = res_json.get("candidates", [])
            if not candidates:
                return None

            parts = candidates[0].get("content", {}).get("parts", [])
            raw_text = "".join(p.get("text", "") for p in parts if "text" in p).strip()

            # Clean markdown code fences if present
            cleaned = raw_text
            if "```" in cleaned:
                match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
                if match:
                    cleaned = match.group(1)
                else:
                    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
                    cleaned = re.sub(r"\s*```$", "", cleaned)

            data = json.loads(cleaned.strip())
            if isinstance(data, dict):
                # Clean false-positive flags that treat standard SEBI dilution as a negative
                if "forensic_flags" in data:
                    data["forensic_flags"] = filter_normal_dilution_flags(data["forensic_flags"])
                if "call_reason" in data and isinstance(data["call_reason"], str):
                    data["call_reason"] = filter_normal_dilution_from_text(data["call_reason"])
                print(f"✅ AI forensic review complete for '{name}': Call = {data.get('call')}")
                return data
        except json.JSONDecodeError:
            print(f"⚠️ Failed to parse AI response as JSON for '{name}'. Using fallback summary.")
            return {
                "call": "DO MORE RESEARCH",
                "call_reason": "Live audit summary generated from available market filings.",
                "forensic_flags": raw_text[:300] + "..." if 'raw_text' in locals() and raw_text else "Check DRHP for pending litigations and promoter pledge.",
                "financial_check": "Verify OFS component and past 3-year cash flow from operations.",
                "valuation_peer_comparison": "Check listed peer P/E multiples on Chittorgarh/Moneycontrol."
            }
        except requests.RequestException as e:
            print(f"⚠️ Network error while fetching AI analysis for '{name}': {e}")
        except Exception as e:
            print(f"⚠️ Unexpected error in AI analysis for '{name}': {e}")

    return None

def enrich_ipos_with_ai_insights(ipos, api_key):
    """
    Enriches Mainboard IPOs where GMP < 30% with AI forensic insights.
    Processes sequentially with pacing to strictly respect Gemini free-tier RPM quotas.
    """
    if not api_key:
        print("ℹ️ GEMINI_API_KEY not set. Skipping AI forensic insights.")
        return

    model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"

    # Candidates: Mainboard IPOs with GMP < 30% (since already filtered, GMP >= 18%)
    candidates = []
    for ipo in ipos:
        category = ipo.get("~IPO_Category", "")
        gmp_raw = ipo.get("GMP", "")
        gmp_calc = ipo.get("~gmp_percent_calc", "")
        _, gmp_pct, _ = extract_gmp_info(gmp_raw, gmp_calc)
        if category != "SME" and gmp_pct < 30.0:
            candidates.append(ipo)

    if not candidates:
        print("ℹ️ No Mainboard IPOs with GMP < 30% found in list. No AI calls needed.")
        return

    print(f"🔍 Found {len(candidates)} Mainboard IPO(s) with GMP < 30%. Running AI forensic checks using '{model}'...")
    for idx, ipo in enumerate(candidates):
        try:
            insights = fetch_ai_forensic_analysis(ipo, api_key, model=model)
            if insights:
                ipo["ai_insights"] = insights
            # Gentle 2-second pause between calls to respect rate limits (15 RPM)
            if idx < len(candidates) - 1:
                time.sleep(2)
        except Exception as e:
            name = ipo.get("~ipo_name") or ipo.get("Name", "IPO")
            print(f"⚠️ Error running AI analysis for '{name}': {e}")

def render_ipo_card(ipo):
    category = ipo.get("~IPO_Category", "IPO")
    name_link = f"https://www.investorgain.com{ipo.get('~urlrewrite_folder_name', '#')}"
    name = ipo.get("~ipo_name") or unescape(re.sub(r"<.*?>", "", ipo.get("Name", "")))
    
    gmp_raw = ipo.get("GMP", "")
    gmp_calc = ipo.get("~gmp_percent_calc", "")
    gmp_abs, gmp_pct, trend = extract_gmp_info(gmp_raw, gmp_calc)
    gmp_trend = ipo.get("gmp_trend")
    
    open_dt = ipo.get("Open", "").split("<")[0].strip()
    close_dt = ipo.get("Close", "").split("<")[0].strip()
    price = ipo.get("Price (₹)") or ipo.get("Price", "") or "-"
    size = unescape(ipo.get("IPO Size", "") or "-")
    
    pe_raw = str(ipo.get("~P/E", "") or "").strip()
    pe_display = pe_raw if pe_raw and pe_raw != "--" else "-"
    
    sub = ipo.get("Sub", "") or "-"
    lot_str = ipo.get("Lot", "")
    rating = parse_rating(ipo.get("Rating", ""))
    anchor = parse_anchor(ipo.get("Anchor", ""))
    status_tag = get_status_tag(ipo.get("~Srt_Open", ""), ipo.get("~Srt_Close", ""))

    # Est Profit per Lot calculation
    profit_str = "-"
    est_profit = 0.0
    try:
        lot_num = int(lot_str)
        if gmp_abs > 0 and lot_num > 0:
            est_profit = gmp_abs * lot_num
            profit_str = f"₹{est_profit:,.0f}"
    except ValueError:
        pass

    category_badge_bg = "#e2e8f0" if category == "IPO" else "#fef3c7"
    category_badge_color = "#334155" if category == "IPO" else "#92400e"
    category_label = "IPO" if category == "IPO" else "SME"

    dates_display = f"{open_dt} – {close_dt}" if open_dt and close_dt else (open_dt or close_dt or "-")

    # Render AI Forensic Box if present
    ai_insights = ipo.get("ai_insights")
    ai_box_html = ""
    if ai_insights:
        call = str(ai_insights.get("call") or "DO MORE RESEARCH").strip().upper()
        is_apply = "APPLY" in call and "NOT" not in call and "AVOID" not in call
        call_badge_bg = "#dcfce7" if is_apply else "#fef3c7"
        call_badge_color = "#15803d" if is_apply else "#b45309"
        border_color = "#16a34a" if is_apply else "#f59e0b"
        call_label = "🟢 APPLY" if is_apply else "🟠 DO MORE RESEARCH"

        call_reason = ai_insights.get("call_reason", "")
        forensic_flags = ai_insights.get("forensic_flags", "")
        financial_check = ai_insights.get("financial_check", "")
        val_comp = ai_insights.get("valuation_peer_comparison", "")

        def _fmt_text(val):
            if not val:
                return "-"
            if isinstance(val, dict):
                items = []
                for k, v in val.items():
                    clean_k = k.replace("_", " ").title()
                    items.append(f"• <b>{clean_k}:</b> {str(v).lstrip('•- ')}")
                return "<br/>".join(items)
            if isinstance(val, list):
                return "<br/>".join(f"• {str(x).lstrip('•- ')}" for x in val if x)
            lines = [l.strip() for l in str(val).split("\n") if l.strip()]
            formatted = []
            for l in lines:
                clean_l = l.lstrip("•- ")
                formatted.append(f"• {clean_l}")
            return "<br/>".join(formatted) if formatted else str(val)

        ai_box_html = f"""
        <!-- AI Forensic Audit Box -->
        <div style="margin-top: 10px; background-color: #f8fafc; border: 1px solid #cbd5e1; border-left: 4px solid {border_color}; border-radius: 5px; padding: 9px 10px; font-size: 11px; line-height: 1.45;">
            <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom: 6px;">
                <tr>
                    <td style="font-weight: 700; color: #0f172a; font-size: 12px; text-align: left; vertical-align: middle;">
                        🔍 AI Forensic Review <span style="font-weight: 400; font-size: 10px; color: #64748b;">(GMP &lt; 30%)</span>
                    </td>
                    <td style="text-align: right; vertical-align: middle;">
                        <span style="background-color: {call_badge_bg}; color: {call_badge_color}; font-size: 10px; font-weight: 800; padding: 2px 7px; border-radius: 4px; display: inline-block;">
                            {call_label}
                        </span>
                    </td>
                </tr>
            </table>
            {f'<div style="font-size: 11px; font-weight: 600; color: #1e293b; margin-bottom: 6px; background-color: #ffffff; padding: 5px 7px; border-radius: 4px; border: 1px dashed #cbd5e1;">💡 <b>Verdict:</b> {call_reason}</div>' if call_reason else ''}
            <div style="color: #334155; margin-top: 4px;">
                <div style="font-weight: 700; color: #0f172a; margin-top: 3px;">⚠️ Forensic &amp; Governance:</div>
                <div style="color: #475569; margin-left: 2px;">{_fmt_text(forensic_flags)}</div>
                
                <div style="font-weight: 700; color: #0f172a; margin-top: 5px;">📊 Financial Health &amp; OFS:</div>
                <div style="color: #475569; margin-left: 2px;">{_fmt_text(financial_check)}</div>
                
                <div style="font-weight: 700; color: #0f172a; margin-top: 5px;">⚖️ Valuation vs Peers:</div>
                <div style="color: #475569; margin-left: 2px;">{_fmt_text(val_comp)}</div>
            </div>
        </div>
        """

    card_html = f"""
    <div class="card" style="border: 1px solid #e2e8f0; border-radius: 6px; padding: 10px 8px; margin-bottom: 10px; background-color: #ffffff; box-shadow: 0 1px 3px rgba(0,0,0,0.04);">
        <!-- Card Header: Selectable Name + Category Badge + (Status / Dates / Rating) Row -->
        <div style="margin-bottom: 8px; padding-bottom: 8px; border-bottom: 1px solid #f1f5f9;">
            <div style="font-size: 15px; font-weight: 700; color: #1e3c72; user-select: all; -webkit-user-select: all; cursor: text; margin-bottom: 6px; line-height: 1.3;">
                {name}
                <span style="background-color: {category_badge_bg}; color: {category_badge_color}; font-size: 10px; padding: 2px 6px; border-radius: 4px; font-weight: 600; vertical-align: middle; margin-left: 4px; display: inline-block;">{category_label}</span>
            </div>
            <table width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                    <td style="text-align: left; vertical-align: middle;">
                        {status_tag}
                        <span style="font-size: 11px; color: #475569; font-weight: 600; margin-left: 4px; vertical-align: middle;">📅 {dates_display}</span>
                    </td>
                    <td style="text-align: right; vertical-align: middle; white-space: nowrap; font-size: 12px;">
                        {rating}
                    </td>
                </tr>
            </table>
        </div>

        <!-- Key Hero Metrics -->
        <div style="background-color: #f8fafc; border-radius: 6px; padding: 8px 10px; margin: 6px 0; border: 1px solid #edf2f7;">
            <table width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                    <td width="50%" style="text-align: left; vertical-align: top;">
                        <div style="font-size: 10px; color: #64748b; text-transform: uppercase; font-weight: 600;">Est. Profit / Lot</div>
                        <div style="font-size: 16px; font-weight: 800; color: #16a34a; margin-top: 2px;">{profit_str}</div>
                        <div style="font-size: 10px; color: #94a3b8; margin-top: 1px;">Lot: {lot_str if lot_str else '-'} shares</div>
                    </td>
                    <td width="50%" style="text-align: right; vertical-align: top;">
                        <div style="font-size: 10px; color: #64748b; text-transform: uppercase; font-weight: 600;">GMP Value</div>
                        <div style="font-size: 16px; font-weight: 800; color: #2563eb; margin-top: 2px;">+{gmp_pct:.2f}%</div>
                        <div style="font-size: 10px; color: #64748b; margin-top: 1px;">(₹{gmp_abs:g}/sh)</div>
                    </td>
                </tr>
            </table>
        </div>

        <!-- Detail Items Table -->
        <table width="100%" cellpadding="3" cellspacing="0" border="0" style="font-size: 12px; color: #334155; margin-top: 6px;">
            <tr>
                <td style="color: #64748b; font-weight: 600; width: 38%;">Issue Price:</td>
                <td style="font-weight: 600;">₹{price}</td>
            </tr>
            <tr>
                <td style="color: #64748b; font-weight: 600;">P/E Ratio:</td>
                <td style="font-weight: 600;">{pe_display}</td>
            </tr>
            <tr>
                <td style="color: #64748b; font-weight: 600;">Subscription:</td>
                <td>{sub}</td>
            </tr>
            <tr>
                <td style="color: #64748b; font-weight: 600;">IPO Size:</td>
                <td>{size}</td>
            </tr>
            <tr>
                <td style="color: #64748b; font-weight: 600;">Anchor Backing:</td>
                <td>{anchor}</td>
            </tr>
            {"<tr><td style='color: #64748b; font-weight: 600;'>GMP Range:</td><td>" + trend + "</td></tr>" if trend else ""}
            {f"<tr><td style='color: #64748b; font-weight: 600; vertical-align: top;'>5-Day Trend:</td><td>{gmp_trend['trend_badge']} <span style='font-size: 11px; color: #64748b; margin-left: 3px;'>({gmp_trend['progression']})</span></td></tr>" if gmp_trend else ""}
        </table>

        {ai_box_html}

        <!-- Button CTA -->
        <div style="margin-top: 8px;">
            <a href="{name_link}" target="_blank" style="display: block; text-align: center; background-color: #2563eb; color: #ffffff; text-decoration: none; font-weight: 600; font-size: 12px; padding: 7px 10px; border-radius: 5px;">View Full Details on InvestorGain ➔</a>
        </div>
    </div>
    """
    return card_html, est_profit, gmp_pct, name

def format_as_html_table(ipos):
    if not ipos:
        return ""

    mainboard_ipos = [ipo for ipo in ipos if ipo.get("~IPO_Category", "") != "SME"]
    sme_ipos = [ipo for ipo in ipos if ipo.get("~IPO_Category", "") == "SME"]

    # Sort each list consistently
    mainboard_ipos.sort(key=get_ipo_sort_key)
    sme_ipos.sort(key=get_ipo_sort_key)

    top_pick_name = ""
    max_gmp_pct = -1.0
    max_profit = 0.0

    mainboard_cards_html = ""
    for ipo in mainboard_ipos:
        card_html, est_profit, gmp_pct, name = render_ipo_card(ipo)
        mainboard_cards_html += card_html
        if est_profit > max_profit:
            max_profit = est_profit
        if gmp_pct > max_gmp_pct:
            max_gmp_pct = gmp_pct
            top_pick_name = name

    sme_cards_html = ""
    for ipo in sme_ipos:
        card_html, est_profit, gmp_pct, name = render_ipo_card(ipo)
        sme_cards_html += card_html
        if est_profit > max_profit:
            max_profit = est_profit
        if gmp_pct > max_gmp_pct:
            max_gmp_pct = gmp_pct
            top_pick_name = name

    content_sections_html = ""

    if mainboard_ipos:
        content_sections_html += f"""
        <div style="margin-top: 14px; margin-bottom: 10px; padding-bottom: 5px; border-bottom: 2px solid #1e3c72;">
            <table width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                    <td style="font-size: 14px; font-weight: 800; color: #1e3c72; text-transform: uppercase; letter-spacing: 0.5px;">
                        🏢 Mainboard IPOs ({len(mainboard_ipos)})
                    </td>
                </tr>
            </table>
        </div>
        {mainboard_cards_html}
        """

    if sme_ipos:
        content_sections_html += f"""
        <div style="margin-top: 18px; margin-bottom: 10px; padding-bottom: 5px; border-bottom: 2px solid #d97706;">
            <table width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                    <td style="font-size: 14px; font-weight: 800; color: #92400e; text-transform: uppercase; letter-spacing: 0.5px;">
                        🚀 SME IPOs ({len(sme_ipos)})
                    </td>
                </tr>
            </table>
        </div>
        {sme_cards_html}
        """

    now_dt = get_ist_now()
    now_formatted = now_dt.strftime("%d-%b-%Y %I:%M %p IST")
    unique_ref = uuid.uuid4().hex[:8]

    summary_box = f"""
    <div class="summary-box" style="background: linear-gradient(135deg, #1e3c72 0%, #2a5298 100%); color: #ffffff; padding: 12px 12px; border-radius: 6px; margin-bottom: 10px; box-shadow: 0 2px 4px rgba(0,0,0,0.08);">
        <div style="font-size: 15px; font-weight: 700; margin-bottom: 6px;">🚀 High GMP Alert Summary</div>
        <div style="font-size: 12px; opacity: 0.95; line-height: 1.5;">
            • <b>Total Opportunities:</b> {len(ipos)} (Mainboard: {len(mainboard_ipos)}, SME: {len(sme_ipos)})<br/>
            • <b>Top Gain Pick:</b> {top_pick_name} (+{max_gmp_pct:.1f}%)<br/>
            {"• <b>Max Est. Profit / Lot:</b> ₹" + f"{max_profit:,.0f}" if max_profit > 0 else ""}
        </div>
    </div>
    """

    html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>High GMP IPO Alert</title>
    <style>
        body {{
            margin: 0;
            padding: 0;
            -webkit-text-size-adjust: 100%;
            -ms-text-size-adjust: 100%;
        }}
        @media only screen and (max-width: 600px) {{
            .email-container {{
                padding: 4px 2px !important;
                border-radius: 0px !important;
                border-left: none !important;
                border-right: none !important;
            }}
            .card {{
                padding: 10px 8px !important;
                margin-bottom: 8px !important;
            }}
            .summary-box {{
                padding: 10px 10px !important;
                margin-bottom: 8px !important;
                border-radius: 6px !important;
            }}
        }}
    </style>
</head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; background-color: #f4f6f9; margin: 0; padding: 0;">
    <!-- Anti-clipping preheader & unique token to prevent Gmail conversation threading fold -->
    <div style="display: none; max-height: 0px; overflow: hidden; font-size: 1px; line-height: 1px; color: #ffffff; opacity: 0;">
        High GMP IPO Alert: {top_pick_name} (+{max_gmp_pct:.1f}%) • {len(ipos)} opportunities • Updated {now_formatted} • Ref #{unique_ref}
        &zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;
    </div>

    <div class="email-container" style="max-width: 600px; margin: 0 auto; background-color: #ffffff; padding: 8px 4px; border: 1px solid #e2e8f0; border-radius: 6px;">
        {summary_box}
        <div style="font-size: 11px; color: #64748b; margin-bottom: 8px; text-align: right;">Updated on {now_formatted}</div>
        {content_sections_html}
        <div style="text-align: center; font-size: 10px; color: #94a3b8; margin-top: 14px; padding-top: 8px; border-top: 1px solid #f1f5f9;">
            Automated Alert System • Data sourced from InvestorGain • Ref: {unique_ref}
        </div>
    </div>
</body>
</html>"""

    return html

def main():
    ipos = fetch_gmp_data()
    filtered_ipos = filter_ipos(ipos)

    if not filtered_ipos:
        print("No IPOs matched your criteria today.")
        return

    # 1. Fetch Day-wise GMP trends for all opportunities in parallel
    try:
        enrich_ipos_with_trends(filtered_ipos)
    except Exception as e:
        print(f"⚠️ Error fetching day-wise trends: {e}. Continuing.")

    # 2. Enrich borderline Mainboard IPOs (<30% GMP) with AI forensic insights
    gemini_api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    try:
        enrich_ipos_with_ai_insights(filtered_ipos, gemini_api_key)
    except Exception as e:
        print(f"⚠️ Error during AI forensic enrichment: {e}. Proceeding with standard email delivery.")
    
    html_body = format_as_html_table(filtered_ipos)

    recipients = os.environ.get("NOTIFY_EMAILS", "")
    now_date_str = get_ist_now().strftime('%d-%b-%Y')
    subject = f"🚨 High GMP IPO Alert - {now_date_str}"

    # Save preview locally for visual verification
    try:
        preview_file = os.path.join(os.path.dirname(__file__), "..", "latest_preview.html")
        with open(preview_file, "w", encoding="utf-8") as f:
            f.write(html_body)
        print(f"📄 Local preview saved to: {os.path.abspath(preview_file)}")
    except Exception as e:
        pass

    if recipients:
        to_emails = [email.strip() for email in recipients.split(",")]
        try:
            send_email(
                subject=subject,
                body=html_body,
                to_emails=to_emails,
                is_html=True
            )
            print(f"Successfully sent GMP Alert to {len(to_emails)} recipients.")
        except Exception as e:
            print(f"❌ Could not send email via SMTP: {e}")
            print("💡 Tip: Check EMAIL_USER and EMAIL_PASSWORD in .env or GitHub Secrets.")
    else:
        print("NOTIFY_EMAILS environment variable not set; skipping email.")

if __name__ == "__main__":
    main()
