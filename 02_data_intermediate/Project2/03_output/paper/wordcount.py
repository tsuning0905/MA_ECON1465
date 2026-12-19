"""Approximate word count of the main text (abstract to conclusion), excluding tables, figures,
equations, inline math, captions, references and the appendix. Run: python wordcount.py"""
import re
from pathlib import Path
s = (Path(__file__).parent / "main.tex").read_text()
s = s.replace("\\$", "USD")
main = s.split("\\begin{abstract}")[1].split("\\begin{thebibliography}")[0]
for env in ["figure", "table", "equation"]:
    main = re.sub(r"\\begin\{" + env + r"\}.*?\\end\{" + env + r"\}", "", main, flags=re.S)
main = re.sub(r"%.*", "", main)
main = re.sub(r"\\input\{[^}]*\}", "", main)
main = re.sub(r"\$[^$]*\$", " X ", main)
main = re.sub(r"\\(citep|citet|cite|ref|label|eqref)\*?(\[[^\]]*\])?\{[^}]*\}", " ref ", main)
main = re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", " ", main)
words = [t for t in re.sub(r"[{}]", " ", main).split() if re.search(r"[A-Za-z0-9]", t)]
print(f"Main-text words (abstract to conclusion): {len(words)}")
