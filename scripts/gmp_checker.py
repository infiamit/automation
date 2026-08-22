import requests
import json
from utils.email_sender import send_email
import os
import re
import uuid
from html import unescape
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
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

def render_ipo_card(ipo):
    category = ipo.get("~IPO_Category", "IPO")
    name_link = f"https://www.investorgain.com{ipo.get('~urlrewrite_folder_name', '#')}"
    name = ipo.get("~ipo_name") or unescape(re.sub(r"<.*?>", "", ipo.get("Name", "")))
    
    gmp_raw = ipo.get("GMP", "")
    gmp_calc = ipo.get("~gmp_percent_calc", "")
    gmp_abs, gmp_pct, trend = extract_gmp_info(gmp_raw, gmp_calc)
    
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
        </table>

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
    
    html_body = format_as_html_table(filtered_ipos)

    recipients = os.environ.get("NOTIFY_EMAILS", "")
    now_date_str = get_ist_now().strftime('%d-%b-%Y')
    subject = f"🚨 High GMP IPO Alert - {now_date_str}"

    if recipients:
        to_emails = [email.strip() for email in recipients.split(",")]
        send_email(
            subject=subject,
            body=html_body,
            to_emails=to_emails,
            is_html=True
        )
        print(f"Successfully sent GMP Alert to {len(to_emails)} recipients.")
    else:
        print("NOTIFY_EMAILS environment variable not set; skipping email.")

if __name__ == "__main__":
    main()
