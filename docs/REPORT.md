# Správa o práci s AI

Prípady, keď bol prvý pokus agenta nesprávny a zachytil ho test, review, nástroj alebo autor. Jeden riadok: čo bolo zle, ako sa to zistilo, čo sa zmenilo. Správy po etapách sú v `docs/reports/`.

- **11. 12. 2026, pracovný postup.** Commit s chybou lintu (dlhý riadok) prešiel, lebo `git add` a `git commit` stáli na samostatnom riadku po zlyhanom `ruff`. Zistilo sa to z výstupu toho istého príkazu; opravené ďalším commitom. Takýto commit má zastaviť hook `commit_gate.py`.
- **13. 12. 2026, upratanie krokov 1–5.** Základ lintu prvý raz zahŕňal aj nerozpoznané zlyhanie («exit code 1») a pri zlyhanom zostavení bol prázdny; zachytilo prvé review, opravené s testami (rozhodnutie 34).
- **13. 12. 2026, upratanie krokov 1–5.** Zoznam zakázanej konfigurácie testov nepoznal súbory pytest 9 (`pytest.toml`); zachytilo review, doplnené.
- **13. 12. 2026, upratanie krokov 1–5.** Programátor (qwen3.5:9b) vrátil vysvetlenie aj ako nový súbor `explanation` a kód ho prijal; zachytil živý beh skillu verify, opravené s testom.
