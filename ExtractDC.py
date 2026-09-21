import os
import re
import calendar
import pdfplumber
from collections import defaultdict
from datetime import datetime

# --- CONFIGURATION ---
FOLDER_PATH = r'C:\Users\User\Documents\BANK STATEMENT'  
OUTPUT_FILE = 'calculated_statements.txt'

def format_month_range(month_year_str):
    """Formats 'MM-YYYY' into '01/MM/YY ~ 31/MM/YY '"""
    dt = datetime.strptime(month_year_str, '%m-%Y')
    last_day = calendar.monthrange(dt.year, dt.month)[1]
    return f"01/{dt.strftime('%m/%y')} ~ {last_day}/{dt.strftime('%m/%y')} "

def process_pdfs(folder_path, output_file):
    monthly_data = defaultdict(lambda: {'deposits': [], 'withdrawals': []})

    for filename in os.listdir(folder_path):
        if not filename.lower().endswith('.pdf'):
            continue
            
        filepath = os.path.join(folder_path, filename)
        print(f"Processing {filename}...")
        
        with pdfplumber.open(filepath) as pdf:
            # Default X-coordinate boundaries (standard for A4 statements)
            dep_x_start = 280
            with_x_start = 380
            bal_x_start = 480
            
            for page in pdf.pages:
                words = page.extract_words()
                if not words:
                    continue
                    
                # 1. Update column zones dynamically if headers are found on this page
                for w in words:
                    if w['top'] < 300: # Only look at the top half for headers
                        text = w['text'].lower()
                        # Supports both English and Malay headers
                        if text == 'deposit' or text == 'simpanan':
                            dep_x_start = w['x0'] - 15
                        elif text == 'withdrawal' or text == 'pengeluaran':
                            with_x_start = w['x0'] - 15
                        elif (text == 'balance' or text == 'baki') and w['x0'] > 400:
                            bal_x_start = w['x0'] - 15

                # 2. Group text horizontally (line-by-line)
                lines = defaultdict(list)
                for w in words:
                    # Group within 4 pixels to account for slight vertical misalignments
                    line_y = round(w['top'] / 4) * 4
                    lines[line_y].append(w)
                    
                current_month_year = None
                
                # 3. Read the page line-by-line from top to bottom
                for line_y in sorted(lines.keys()):
                    line_words = sorted(lines[line_y], key=lambda x: x['x0'])
                    line_text = " ".join([w['text'] for w in line_words]).lower()
                    
                    # Skip summary and carry-forward balances so we don't accidentally double-count totals
                    if 'total' in line_text or 'jumlah' in line_text or 'balance' in line_text or 'baki' in line_text:
                        continue
                        
                    # Look for the transaction date (DD-MM-YYYY)
                    date_match = re.search(r'\d{2}-(\d{2}-\d{4})', line_text)
                    if date_match:
                        current_month_year = date_match.group(1)
                        
                    # If we are currently tracking a month, look for currency amounts
                    if current_month_year:
                        for w in line_words:
                            text = w['text']
                            x0 = w['x0'] # The exact horizontal position of the word
                            
                            # Clean thousands separators (e.g., 1,500.00 -> 1500.00)
                            clean_text = text.replace(',', '')
                            
                            # Check if the word is a monetary format
                            if re.fullmatch(r'\d+\.\d{2}', clean_text):
                                # Route the number based strictly on its physical X-position
                                if dep_x_start <= x0 < with_x_start:
                                    monthly_data[current_month_year]['deposits'].append(clean_text)
                                elif with_x_start <= x0 < bal_x_start:
                                    monthly_data[current_month_year]['withdrawals'].append(clean_text)

    # 4. Write data to the text file formatted for Excel
    with open(output_file, 'w', encoding='utf-8') as f:
        # Sort data chronologically
        sorted_months = sorted(monthly_data.keys(), key=lambda x: datetime.strptime(x, '%m-%Y'))
        
        for month_year in sorted_months:
            data = monthly_data[month_year]
            
            header_str = format_month_range(month_year)
            f.write(f'"{header_str}"\n')
            
            deposits = data['deposits']
            f.write("deposit simpanan\n")
            f.write("=" + "+".join(deposits) if deposits else "=0")
            f.write("\n")
                
            withdrawals = data['withdrawals']
            f.write("withdrawal pengeluaran\n")
            f.write("=" + "+".join(withdrawals) if withdrawals else "=0")
            f.write("\n\n")

    print(f"\nExtraction complete! Results saved to {output_file}")

if __name__ == "__main__":
    if os.path.exists(FOLDER_PATH):
        process_pdfs(FOLDER_PATH, OUTPUT_FILE)
    else:
        print(f"Error: The folder '{FOLDER_PATH}' does not exist.")