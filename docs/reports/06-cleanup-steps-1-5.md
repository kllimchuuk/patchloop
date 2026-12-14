# Správa 06 — upratanie krokov 1–5

```
ZVIT 2026-12-13 — upratanie krokov 1–5 (vetva refactor/steps-1-5-cleanup)
Hotovo: celková analýza (33 bodov, každá chyba overená pokusom) a podľa rozhodnutia 34 opravy chýb A1–A9, zmeny správania B10–B17, refaktoring C18–C25 a drobnosti D; navyše chyba nájdená živým behom (model vrátil vysvetlenie aj ako súbor `explanation`) a nálezy dvoch review.
Čísla: `uv run pytest -q`: 748 prešlo (pred upratovaním 671); `uv run ruff check .` a `uv run ruff format --check .` čisté; `uv run pytest -m docker -q` pri bežiacej Ollame: 13 prešlo vrátane smoke testu s modelom (37,4 s). Živé behy s `qwen3.5:9b-q4_K_M`, po jednom behu, nie štatistika, po commite d61f2b4: verify bez popisu fixed/normal, PASS; verify s popisom fixed/normal, Tester test prijal, PASS; projekt s nálezom lintu (`import os`) a popisom: Tester spustený, fixed/normal, 33,0 s; projekt s nedeklarovanou závislosťou: chyba prostredia, kód 2, 1,5 s (predtým model zmazal `import requests` a beh skončil fixed).
Odchýlky od SPEC: žiadne nové; SPEC §5, §6, §8, §10, §12 zosúladené s rozhodnutím 34.
Potrebné rozhodnutie: (1) Súbor so syntaktickou chybou v pôvodnom kóde: ruff 0.17.7 v ňom hlási len `invalid-syntax`, ostatné nálezy (napr. F401) skryje; po oprave syntaxe sa staré nálezy toho súboru rátajú ako nové. Odporúčanie: nálezy lintu v súboroch, ktoré mali v origináli `invalid-syntax`, nepočítať ako zlyhanie (cena: nový nález v tom istom súbore sa tiež nezapočíta). Alternatíva: nechať tak a model ich opraví ako súčasť diffu. (2) Návrh N7 z výskumu (odmietnuť celý súbor s vynechaným kódom «... rest unchanged ...») do tejto vetvy nevošiel.
Review: branch-reviewer dvakrát. Prvý (073b8ee): Fix before merge, tri Important (nerozpoznané zlyhanie lintu sa dostalo do základu; pri zlyhanom zostavení bol základ prázdny; chýbali `pytest.toml`, `.pytest.toml`, `.pytest.ini`) a päť Minor; opravené s testami v d61f2b4. Druhý (d61f2b4): bez blokujúcich nálezov, štyri Minor; opravené v e666882, ktorý review už neprešiel.
Ďalej: autor pushne vetvu a otvorí pull request; potom SPEC §14 krok 6 — Recenzent a linter.
```

## Čo sa urobilo

- **Chyby:** patch, ktorý sa líši len koncovým novým riadkom, už nie je `fixed` s prázdnym diffom; cesta pod existujúcim súborom je premárnený pokus, nie pád behu; kópie sa mažú aj s adresármi len na čítanie a nezmazaná kópia je varovanie, nie strata výsledku; neúspešné kopírovanie nenechá kópiu v `/tmp`; riadok z cudzieho rámca sa nepripisuje testu; `runs_dir` s inou veľkosťou písmen sa odmietne; `.git` bez ohľadu na veľkosť písmen; manifest sa nečíta cez odkaz; `.envrc`, `.netrc`, `.pypirc`, `*.env` sa nekopírujú.
- **Správanie (rozhodnutie 34):** základ lintu; chýbajúca závislosť je chyba prostredia; Programátor nesmie meniť existujúce testy ani konfiguráciu kontrol; testy bez `-x`; `patchloop.yml` projektu len s kľúčmi projektu, bez hľadania v aktuálnom priečinku; časový limit modelu je premárnený pokus; záznam nesie model a `prompt_version`; pripnuté verzie nástrojov.
- **Refaktoring:** `scoring.py` (pravidlá porovnania a zastavenia), `agents/prompting.py`, rozdelené dlhé funkcie (`Engine.tester`, `cli.fix`, `apply_record`), `FakeLLMClient` a `workspace()` v `tests/support/`, `check_environment`, typy klienta Dockeru, bez `assert` v grafe.

## Známe obmedzenia

- Cache odpovedí modelu sa zapojí až s databázou (krok 7).
- Podpora poetry a priečinka `requirements/` chýba: takýto projekt teraz skončí jasnou chybou prostredia, nie opravou.
- Živé behy sú po jednom na malých projektoch; beh na projekte Django alebo FastAPI nemeraný.
