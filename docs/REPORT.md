# Správa o práci s AI

Prípady, keď bol prvý pokus agenta nesprávny a zachytil ho test, review, nástroj alebo autor. Jeden riadok: čo bolo zle, ako sa to zistilo, čo sa zmenilo. Správy po etapách sú v `docs/reports/`.

- **11. 12. 2026, pracovný postup.** Commit s chybou lintu (dlhý riadok) prešiel, lebo `git add` a `git commit` stáli na samostatnom riadku po zlyhanom `ruff`. Zistilo sa to z výstupu toho istého príkazu; opravené ďalším commitom. Takýto commit má zastaviť hook `commit_gate.py`.
