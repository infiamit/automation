import requests
import json
from utils.email_sender import send_email
import os
import re
from html import unescape
from datetime import datetime
from dotenv import load_dotenv
load_dotenv()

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
    today = datetime.today().date()
    open_date = parse_close_date_iso(srt_open)
    close_date = parse_close_date_iso(srt_close)
    
    if open_date and close_date:
        if open_date <= today <= close_date:
            if today == close_date:
                return '<span style="background-color: #dc3545; color: #ffffff; padding: 2px 6px; border-radius: 10px; font-size: 10px; font-weight: bold;">🔴 CLOSING TODAY</span>'
            return '<span style="background-color: #28a745; color: #ffffff; padding: 2px 6px; border-radius: 10px; font-size: 10px; font-weight: bold;">🟢 OPEN NOW</span>'
        elif today < open_date:
            return '<span style="background-color: #ffc107; color: #212529; padding: 2px 6px; border-radius: 10px; font-size: 10px; font-weight: bold;">🟡 UPCOMING</span>'
    return '<span style="background-color: #6c757d; color: #ffffff; padding: 2px 6px; border-radius: 10px; font-size: 10px; font-weight: bold;">⚪ CLOSED</span>'

def get_ipo_sort_key(ipo):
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
        
    return (est_profit, gmp_pct)

def filter_ipos(ipos):
    filtered = []
    today = datetime.today().date()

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

    # Sort filtered IPOs by highest profit per lot and GMP percentage descending
    filtered.sort(key=get_ipo_sort_key, reverse=True)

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
    pe = ipo.get("~P/E", "") or "-"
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

    category_badge_color = "#e2e8f0" if category == "IPO" else "#fef3c7"
    category_text_color = "#334155" if category == "IPO" else "#92400e"
    category_label = "Mainboard" if category == "IPO" else "SME"

    card_html = f"""
    <div style="border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px; margin-bottom: 10px; background-color: #ffffff;">
        <!-- Card Header -->
        <div style="margin-bottom: 6px; padding-bottom: 6px; border-bottom: 1px solid #f1f5f9;">
            <table width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                    <td style="vertical-align: middle;">
                        <div style="margin-bottom: 4px;">
                            <a href="{name_link}" target="_blank" style="font-size: 16px; font-weight: 700; color: #1e3c72; text-decoration: none;">{name}</a>
                            <span style="background-color: {category_badge_color}; color: {category_text_color}; font-size: 10px; padding: 2px 5px; border-radius: 4px; font-weight: 600; margin-left: 4px;">{category_label}</span>
                        </div>
                        <div>
                            {status_tag}
                        </div>
                    </td>
                    <td style="text-align: right; vertical-align: middle; white-space: nowrap; padding-left: 6px;">
                        <div style="font-size: 10px; color: #64748b; margin-bottom: 2px; font-weight: 600;">Copy Name:</div>
                        <span style="display: inline-block; font-size: 11px; color: #0f172a; background-color: #f1f5f9; border: 1px solid #cbd5e1; border-radius: 4px; padding: 3px 7px; font-family: monospace; font-weight: 700; user-select: all; -webkit-user-select: all; cursor: pointer;" title="Click or tap to select name">
                            📋 <code style="user-select: all; -webkit-user-select: all; font-family: monospace; font-weight: 700;">{name}</code>
                        </span>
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
                        <div style="font-size: 16px; font-weight: 800; color: #16a34a; margin-top: 1px;">{profit_str}</div>
                        <div style="font-size: 10px; color: #94a3b8;">Lot: {lot_str if lot_str else '-'} shares</div>
                    </td>
                    <td width="50%" style="text-align: right; vertical-align: top;">
                        <div style="font-size: 10px; color: #64748b; text-transform: uppercase; font-weight: 600;">GMP Value</div>
                        <div style="font-size: 16px; font-weight: 800; color: #2563eb; margin-top: 1px;">+{gmp_pct:.2f}%</div>
                        <div style="font-size: 10px; color: #64748b;">(₹{gmp_abs:g}/sh)</div>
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
                <td style="color: #64748b; font-weight: 600;">Open & Close:</td>
                <td><b>{open_dt}</b> to <b>{close_dt}</b></td>
            </tr>
            <tr>
                <td style="color: #64748b; font-weight: 600;">Demand Rating:</td>
                <td>{rating}</td>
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
        <div style="margin-top: 14px; margin-bottom: 8px; padding-bottom: 4px; border-bottom: 2px solid #1e3c72;">
            <span style="font-size: 14px; font-weight: 800; color: #1e3c72; text-transform: uppercase; letter-spacing: 0.5px;">🏢 Mainboard IPOs ({len(mainboard_ipos)})</span>
        </div>
        {mainboard_cards_html}
        """

    if sme_ipos:
        content_sections_html += f"""
        <div style="margin-top: 18px; margin-bottom: 8px; padding-bottom: 4px; border-bottom: 2px solid #d97706;">
            <span style="font-size: 14px; font-weight: 800; color: #92400e; text-transform: uppercase; letter-spacing: 0.5px;">🚀 SME IPOs ({len(sme_ipos)})</span>
        </div>
        {sme_cards_html}
        """

    summary_box = f"""
    <div style="background: linear-gradient(135deg, #1e3c72 0%, #2a5298 100%); color: #ffffff; padding: 12px 14px; border-radius: 8px; margin-bottom: 12px;">
        <div style="font-size: 16px; font-weight: 700; margin-bottom: 6px;">🚀 High GMP Alert Summary</div>
        <div style="font-size: 12px; opacity: 0.95; line-height: 1.4;">
            • <b>Total Opportunities:</b> {len(ipos)} (Mainboard: {len(mainboard_ipos)}, SME: {len(sme_ipos)})<br/>
            • <b>Top Gain Pick:</b> {top_pick_name} (+{max_gmp_pct:.1f}%)<br/>
            {"• <b>Max Est. Profit / Lot:</b> ₹" + f"{max_profit:,.0f}" if max_profit > 0 else ""}
        </div>
    </div>
    """

    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
    </head>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; background-color: #f4f6f9; margin: 0; padding: 4px;">
        <div style="max-width: 600px; margin: 0 auto; background-color: #ffffff; padding: 10px 8px; border-radius: 8px;">
            {summary_box}
            <div style="font-size: 11px; color: #64748b; margin-bottom: 10px; text-align: right;">Updated on {datetime.today().strftime('%d-%b-%Y')}</div>
            {content_sections_html}
            <div style="text-align: center; font-size: 10px; color: #94a3b8; margin-top: 12px;">
                Automated Alert System • Data sourced from InvestorGain
            </div>
        </div>
    </body>
    </html>
    """

    return html

def main():
    ipos = fetch_gmp_data()
    filtered_ipos = filter_ipos(ipos)

    if not filtered_ipos:
        print("No IPOs matched your criteria today.")
        return
    
    html_body = format_as_html_table(filtered_ipos)

    recipients = os.environ.get("NOTIFY_EMAILS", "")
    if recipients:
        to_emails = [email.strip() for email in recipients.split(",")]
        send_email(
            subject="🚨 High GMP IPO Alert - " + datetime.today().strftime('%d-%b-%Y'),
            body=html_body,
            to_emails=to_emails,
            is_html=True
        )
    else:
        print("NOTIFY_EMAILS environment variable not set; skipping email.")

if __name__ == "__main__":
    main()
