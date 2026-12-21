import os
import re
import pdfplumber
from collections import defaultdict

MONTH_NAMES = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def clean_signed_balance(val):
    """Parse a balance cell like '89,473.81 CR' or '1,234.56 DR' into a signed float."""
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if not s:
        return None
    m = re.match(r"^(-?\d+(?:\.\d+)?)\s*(CR|DR)?$", s, re.IGNORECASE)
    if not m:
        return None
    amount = float(m.group(1))
    if (m.group(2) or "").upper() == "DR":
        amount = -amount
    return amount


def clean_plain_amount(val):
    """Parse a debit/credit cell (plain number, no CR/DR suffix)."""
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def format_equation(values):
    valid_vals = [v for v in values if v != 0.0]
    parts = [str(int(v)) if v.is_integer() else str(v) for v in valid_vals]
    return "+".join(parts) if parts else "0"


# ---------------------------------------------------------------------------
# Format 1: Alliance Bank style -- pdfplumber finds a real table (gridlines),
# but each page's table is one giant row where the Date/Balance columns list
# one entry per transaction while Debit/Credit only list the non-blank
# amounts (sparse). Amounts are recovered from the balance-column deltas.
# ---------------------------------------------------------------------------

def split_cell_lines(cell):
    if cell is None:
        return []
    return [line.strip() for line in str(cell).splitlines() if line.strip()]


def format_statement_date_ddmmyy(raw_date):
    raw_date = raw_date.strip()
    match_6digit = re.match(r"^(\d{6})$", raw_date)
    if match_6digit:
        return match_6digit.group(1)
    match_slash = re.match(r"^(\d{2})/(\d{2})$", raw_date)
    if match_slash:
        return f"{match_slash.group(1)}{match_slash.group(2)}"
    return None


def is_alliance_header_row(row):
    c0 = str(row[0]) if row[0] else ""
    return "Date" in c0 and "Tarikh" in c0


def get_alliance_column_layout(row):
    """Return (debit_idx, credit_idx, balance_idx) for a 5- or 6-column row."""
    if len(row) >= 6:
        return 3, 4, 5
    elif len(row) >= 5:
        return 2, 3, 4
    return None


def extract_alliance_bank(pdf, daily_data):
    prev_balance = None  # running balance carried across pages within this file

    for page in pdf.pages:
        for table in page.extract_tables():
            for row in table:
                if len(row) < 5:
                    continue
                if is_alliance_header_row(row):
                    continue

                layout = get_alliance_column_layout(row)
                if layout is None:
                    continue
                debit_idx, credit_idx, balance_idx = layout

                date_lines = split_cell_lines(row[0])
                debit_lines = split_cell_lines(row[debit_idx])
                credit_lines = split_cell_lines(row[credit_idx])
                balance_lines = split_cell_lines(row[balance_idx])

                # The "TOTAL DEBIT/CREDIT" summary row has no date and no
                # balance entries at all -- skip it explicitly so it never
                # gets attributed to the last transaction date.
                if not date_lines and not balance_lines:
                    continue

                # date_lines and balance_lines are 1:1 with actual
                # transaction rows. debit_lines/credit_lines are SPARSE
                # (only non-blank amounts, in order) and must be consumed as
                # queues, matched via the balance delta's sign -- not by
                # shared index with date_lines.
                if len(date_lines) != len(balance_lines):
                    continue

                debit_queue = [clean_plain_amount(v) for v in debit_lines]
                credit_queue = [clean_plain_amount(v) for v in credit_lines]
                d_idx = 0
                c_idx = 0

                for i in range(len(date_lines)):
                    formatted_date = format_statement_date_ddmmyy(date_lines[i])
                    bal = clean_signed_balance(balance_lines[i])
                    if bal is None:
                        continue

                    if prev_balance is None:
                        # First balance ever seen in this file = the opening
                        # balance -- not itself a transaction.
                        prev_balance = bal
                        continue

                    delta = round(bal - prev_balance, 2)

                    if abs(delta) < 0.005:
                        # e.g. the duplicated "ENDING BALANCE" row, which
                        # repeats the prior balance with no actual movement.
                        prev_balance = bal
                        continue

                    if not formatted_date:
                        prev_balance = bal
                        continue

                    if delta > 0:
                        amt = credit_queue[c_idx] if c_idx < len(credit_queue) else abs(delta)
                        c_idx += 1
                        daily_data[formatted_date]["credit"].append(amt)
                    else:
                        amt = debit_queue[d_idx] if d_idx < len(debit_queue) else abs(delta)
                        d_idx += 1
                        daily_data[formatted_date]["debit"].append(amt)

                    prev_balance = bal


# ---------------------------------------------------------------------------
# Format 2: Public Bank style -- no table gridlines at all, so pdfplumber's
# extract_tables() returns nothing. Instead we read words by position: each
# physical line has a date (DD/MM, only present when the day changes) at the
# far left, and Debit/Credit/Balance are separate right-aligned number
# columns identified by their consistent x1 (right edge) position on the
# page. The debit/credit amount sits on the SAME line as its balance, so no
# delta-based reassignment is needed -- but we still check the delta as a
# safety cross-check and to skip "Balance B/F"/"Balance C/F" repeat lines.
# ---------------------------------------------------------------------------

def find_statement_month_year(pdf):
    for page in pdf.pages:
        text = page.extract_text() or ""
        m = re.search(r"Statement Date\s+(\d{1,2})\s+(\w{3})\s+(\d{4})", text)
        if m:
            month_name, year = m.group(2), int(m.group(3))
            if month_name in MONTH_NAMES:
                return MONTH_NAMES[month_name], year
    return None


def extract_public_bank(pdf, daily_data):
    stmt = find_statement_month_year(pdf)
    if stmt is None:
        return False  # couldn't find a statement date -- not this format
    stmt_month, stmt_year = stmt

    prev_balance = None
    current_date_key = None  # (dd, mm) as strings, carried across lines/pages

    for page in pdf.pages:
        words = page.extract_words()
        if not words:
            continue
        lines = defaultdict(list)
        for w in words:
            lines[round(w["top"], 1)].append(w)

        # Find the table header row(s) on this page (bilingual: "TARIKH.../
        # DATE...") so we never read amounts from the summary box above it
        # (e.g. "Jumlah Kredit / Total Credits" happens to sit at the same
        # x-position as the Balance column).
        header_cutoff = None
        for top, line in lines.items():
            texts = [w["text"] for w in line]
            if "TARIKH" in texts or ("DATE" in texts and "TRANSACTION" in texts):
                header_cutoff = max(header_cutoff or 0, top)
        if header_cutoff is None:
            continue  # no transaction table on this page (e.g. a pure ad page)

        for top in sorted(lines.keys()):
            if top <= header_cutoff:
                continue
            line = sorted(lines[top], key=lambda w: w["x0"])

            date_token = None
            if line and 50 <= line[0]["x0"] <= 65:
                m2 = re.match(r"^(\d{2})/(\d{2})$", line[0]["text"])
                if m2:
                    date_token = (m2.group(1), m2.group(2))
            if date_token:
                current_date_key = date_token

            debit_val = credit_val = balance_val = None
            for w in line:
                t = w["text"]
                if not re.match(r"^-?[\d,]+\.\d{2}$", t):
                    continue
                x1 = w["x1"]
                if abs(x1 - 352.9) < 4:
                    debit_val = clean_plain_amount(t)
                elif abs(x1 - 428.9) < 4:
                    credit_val = clean_plain_amount(t)
                elif abs(x1 - 525.7) < 4:
                    balance_val = clean_plain_amount(t)

            if balance_val is None:
                continue

            if prev_balance is None:
                # First balance in the file ("Balance From Last Statement") --
                # the opening balance, not itself a transaction.
                prev_balance = balance_val
                continue

            delta = round(balance_val - prev_balance, 2)

            if abs(delta) < 0.005:
                # "Balance B/F" / "Balance C/F" / "Closing Balance" repeat
                # lines with no real movement.
                prev_balance = balance_val
                continue

            if current_date_key is None:
                prev_balance = balance_val
                continue

            dd, mm = current_date_key
            # Dates outside the statement's own month (e.g. "31/12" on a
            # January statement) belong to the previous year.
            yy = stmt_year if int(mm) == stmt_month else stmt_year - 1
            formatted_date = f"{dd}{mm}{yy % 100:02d}"

            if delta > 0:
                amt = credit_val if credit_val is not None else abs(delta)
                daily_data[formatted_date]["credit"].append(amt)
            else:
                amt = debit_val if debit_val is not None else abs(delta)
                daily_data[formatted_date]["debit"].append(amt)

            prev_balance = balance_val

    return True


# ---------------------------------------------------------------------------

def process_bank_statements(folder_path, output_filename="output.txt"):
    daily_data = defaultdict(lambda: {"debit": [], "credit": []})

    for filename in sorted(os.listdir(folder_path)):
        if not filename.lower().endswith(".pdf"):
            continue
        file_path = os.path.join(folder_path, filename)

        with pdfplumber.open(file_path) as pdf:
            # Auto-detect format: if the first few pages have a real
            # extractable table, treat it as Alliance-Bank-style; otherwise
            # fall back to the position-based Public-Bank-style parser.
            has_table = any(page.extract_tables() for page in pdf.pages[:3])
            if has_table:
                extract_alliance_bank(pdf, daily_data)
            else:
                handled = extract_public_bank(pdf, daily_data)
                if not handled:
                    print(f"Skipped {filename}: unrecognised statement format.")

    def chronological_key(date_str):
        # date_str is DDMMYY -- sort by (YY, MM, DD) so days fall in true
        # calendar order instead of alphabetically (which groups all "01st"
        # of every month together, then all "02nd", etc.)
        dd, mm, yy = date_str[0:2], date_str[2:4], date_str[4:6]
        return (yy, mm, dd)

    with open(output_filename, "w", encoding="utf-8") as f:
        for date, amounts in sorted(daily_data.items(), key=lambda item: chronological_key(item[0])):
            debit_eq = format_equation(amounts["debit"])
            credit_eq = format_equation(amounts["credit"])
            f.write(f"{date}\n")
            f.write(f"debit ={debit_eq}\n")
            f.write(f"kredit ={credit_eq}\n")

    if daily_data:
        print(f"Data successfully extracted and saved to {output_filename}")
    else:
        print(f"No transaction data was extracted from {folder_path}. Check the PDF layout.")


if __name__ == "__main__":
    folder_directory = r"C:\Users\User\Documents\BANK STATEMENT\PBB"
    process_bank_statements(folder_directory, "daily_sum_equations.txt")
