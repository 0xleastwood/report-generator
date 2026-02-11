#!/usr/bin/env python3
"""
Post-process protocol_summary.tex to fix table formatting issues from pandoc.
"""

import re

def fix_protocol_summary_table():
    with open('./working/protocol_summary.tex', 'r') as f:
        content = f.read()
    
    # Find the longtable and replace it with a properly formatted version
    # Match the entire longtable environment
    longtable_pattern = re.compile(
        r'\{\\def\\LTcaptype\{none\}.*?\\begin\{longtable\}.*?\\end\{longtable\}\s*\}',
        re.DOTALL
    )
    
    match = longtable_pattern.search(content)
    if match:
        old_table = match.group(0)
        
        # Extract the data rows (everything between the header mess and \end{longtable})
        # Find rows that start with \textbf{
        row_pattern = re.compile(r'(\\textbf\{[^}]+\}\s*&\s*.*?)\s*\\\\', re.DOTALL)
        rows = row_pattern.findall(old_table)
        
        # Build the new table
        new_table = r'''{\def\LTcaptype{none}
\begin{longtable}{|p{4cm}|p{11cm}|}
\hline
\textbf{Area} & \textbf{Description} \\
\hline
'''
        for row in rows:
            # Clean up the row content
            cleaned_row = ' '.join(row.split())
            new_table += cleaned_row + r' \\' + '\n\\hline\n'
        
        new_table += r'\end{longtable}' + '\n}'
        
        content = content.replace(old_table, new_table)
    
    with open('./working/protocol_summary.tex', 'w') as f:
        f.write(content)
    
    print("Fixed table formatting in protocol_summary.tex")

if __name__ == '__main__':
    fix_protocol_summary_table()
