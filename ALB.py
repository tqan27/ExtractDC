import os
import re
import pdfplumber
from collections import defaultdict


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


def split_cell_lines(cell):
    if cell is None:
        return []
    return [line.strip() for line in str(cell).splitlines() if line.strip()]


def format_statement_date(raw_date):
    raw_date = raw_date.strip()
    match_6digit = re.match(r"^(\d{6})$", raw_date)
    if match_6digit:
        return match_6digit.group(1)
    match_slash = re.match(r"^(\d{2})/(\d{2})$", raw_date)
    if match_slash:
        return f"{match_slash.group(1)}{match_slash.group(2)}"
    return None


def is_header_row(row):
    c0 = str(row[0]) if row[0] else ""
    return "Date" in c0 and "Tarikh" in c0


def get_column_layout(row):
    """Return (debit_idx, credit_idx, balance_idx) for a 5- or 6-column row."""
    if len(row) >= 6:
        return 3, 4, 5
    elif len(row) >= 5:
        return 2, 3, 4
    return None


def process_bank_statements(folder_path, output_filename="output.txt"):
    daily_data = defaultdict(lambda: {"debit": [], "credit": []})

    for filename in sorted(os.listdir(folder_path)):
        if not filename.lower().endswith(".pdf"):
            continue
        file_path = os.path.join(folder_path, filename)

        # Running balance is carried ACROSS pages within one statement file,
        # since debit/credit amounts are recovered from balance deltas, not
        # from positional alignment with the date column.
        prev_balance = None

        with pdfplumber.open(file_path) as pdf:
            for page in pdf.pages:
                for table in page.extract_tables():
                    for row in table:
                        if len(row) < 5:
                            continue
                        if is_header_row(row):
                            continue

                        layout = get_column_layout(row)
                        if layout is None:
                            continue
                        debit_idx, credit_idx, balance_idx = layout

                        date_lines = split_cell_lines(row[0])
                        debit_lines = split_cell_lines(row[debit_idx])
                        credit_lines = split_cell_lines(row[credit_idx])
                        balance_lines = split_cell_lines(row[balance_idx])

                        # The "TOTAL DEBIT/CREDIT" summary row has no date and
                        # no balance entries at all -- skip it explicitly so it
                        # never gets attributed to the last transaction date.
                        if not date_lines and not balance_lines:
                            continue

                        # date_lines and balance_lines are 1:1 with actual
                        # transaction rows. debit_lines/credit_lines are SPARSE
                        # (only non-blank amounts, in order) and must be
                        # consumed as queues, matched via the balance delta's
                        # sign -- not by shared index with date_lines.
                        if len(date_lines) != len(balance_lines):
                            # Malformed/unexpected row shape; skip rather than
                            # risk silently misassigning amounts.
                            continue

                        debit_queue = [clean_plain_amount(v) for v in debit_lines]
                        credit_queue = [clean_plain_amount(v) for v in credit_lines]
                        d_idx = 0
                        c_idx = 0

                        for i in range(len(date_lines)):
                            formatted_date = format_statement_date(date_lines[i])
                            bal = clean_signed_balance(balance_lines[i])
                            if bal is None:
                                continue

                            if prev_balance is None:
                                # First balance ever seen in this file = the
                                # opening balance -- not itself a transaction.
                                prev_balance = bal
                                continue

                            delta = round(bal - prev_balance, 2)

                            if abs(delta) < 0.005:
                                # e.g. the duplicated "ENDING BALANCE" row,
                                # which repeats the prior balance with no
                                # actual movement.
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
        print(f"No transaction data was extracted from {folder_path}. Check the PDF table layout.")


if __name__ == "__main__":
    folder_directory = r"C:\Users\User\Documents\BANK STATEMENT\PBB"
    process_bank_statements(folder_directory, "daily_sum_equations.txt")
