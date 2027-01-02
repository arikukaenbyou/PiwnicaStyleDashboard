#!/usr/bin/env python3
"""Co ma sprawdzić przebieg CI: wszystko, tylko zmiany czy nic. Opis i powody: tools/ci/README.md (repo afterlife).

Wzorzec leży w afterlife (tools/ci/zakres-zmian.py). Pozostałe repo mają identyczną kopię, więc poprawka idzie do
wszystkich: afterlife, rpg-lab (tools/ci/), luneta, companion_app, PiwnicaStyleDashboard (scripts/).

Zasada: pomijamy tylko to, co na pewno już sprawdzono. Każda wątpliwość oznacza pełny przebieg.

  PR               wybor: zmiany od miejsca, w którym gałąź odeszła od bazy
  main, tag        wybor: zmiany od ostatniego zielonego commita na main, a nie od poprzedniego commita. Dzięki temu
                   czerwony albo anulowany przebieg nie gubi swoich zmian: sprawdzi je następny
                   nic: commit jest już zielony albo scalenie dało dokładnie drzewo zielonego PR-a na zielonym main
  tag wydania      pelny, gdy to większe wydanie albo co piąte (vX.0.0, vX.5k.0, vX.Y.5k)
  ręcznie, harmonogram, cokolwiek innego   pelny

Wejście (env): ZDARZENIE, REF, SHA, BAZA_PR, API, REPO, TOKEN. Wyjście: `tryb=pelny|wybor|nic`, powód na stderr,
a w pliku z --lista zmienione ścieżki (także przy `nic`; przy `pelny` plik jest pusty).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request

GLEBOKOSC = 60  # tyle historii dociągamy, żeby znaleźć wspólnego przodka i ostatni zielony commit
PRZODKOWIE = 30


class Pelny(Exception):
    """Powód pełnego przebiegu."""


def git(*arg: str) -> str:
    wynik = subprocess.run(["git", "-c", "core.quotePath=false", *arg], capture_output=True, text=True, timeout=300)
    if wynik.returncode:
        raise Pelny(f"git {arg[0]}: {wynik.stderr.strip()[-200:]}")
    return wynik.stdout.strip()


def jest(*arg: str) -> bool:
    return subprocess.run(["git", *arg], capture_output=True, timeout=300).returncode == 0


def dociagnij(*co: str) -> None:
    """Historia bez treści plików. Serwer bez obsługi filtra dostaje zwykłą prośbę."""
    for filtr in (["--filter=blob:none"], []):
        if jest("fetch", "-q", "--no-tags", f"--depth={GLEBOKOSC}", *filtr, "origin", *co):
            return
    raise Pelny(f"nie udało się pobrać historii ({', '.join(co)})")


def duze_wydanie(ref: str) -> bool:
    m = re.fullmatch(r"refs/tags/v(\d+)\.(\d+)\.(\d+)", ref)
    if not m:
        return False
    minor, latka = int(m[2]), int(m[3])
    return latka % 5 == 0 if latka else minor % 5 == 0


def zielony(sha: str, kontekst: str, pr: bool) -> bool:
    """Czy ostatni zakończony wynik zadania dla commita jest zielony.

    Późniejszy czerwony unieważnia wcześniejszy zielony. `pending` odpada: bieżący przebieg sam taki dopisuje.
    Wynik z PR-a mówi o zmianach względem bazy, więc liczy się osobno.
    """
    adres = f"{os.environ['API']}/repos/{os.environ['REPO']}/commits/{sha}/statuses?limit=100"
    prosba = urllib.request.Request(adres, headers={"Authorization": f"token {os.environ.get('TOKEN', '')}"})
    try:
        with urllib.request.urlopen(prosba, timeout=20) as odp:
            statusy = json.load(odp)
        pasuje = [
            s for s in statusy
            if s["context"].startswith(f"{kontekst} (") and s["context"].endswith("(pull_request)") == pr and s["status"] != "pending"
        ]
        return bool(pasuje) and max(pasuje, key=lambda s: s["id"])["status"] == "success"
    except (OSError, ValueError, KeyError, TypeError) as blad:
        raise Pelny(f"nie udało się odczytać wyników CI: {blad}") from blad


def roznice(od: str) -> list[str]:
    return [p for p in git("diff", "--no-renames", "--name-only", od, "HEAD").splitlines() if p]


def zakres(kontekst: str) -> tuple[str, str, list[str]]:
    zdarzenie, ref = os.environ.get("ZDARZENIE", ""), os.environ.get("REF", "")
    if zdarzenie == "pull_request":
        dociagnij(os.environ["BAZA_PR"])
        cel = git("rev-parse", "FETCH_HEAD")
        dociagnij(os.environ["SHA"])
        baza = git("merge-base", cel, "HEAD")
        return "wybor", f"zmiany PR-a od {baza[:9]}", roznice(baza)
    if zdarzenie != "push":
        raise Pelny(f"zdarzenie: {zdarzenie or 'brak'}")
    if duze_wydanie(ref):
        raise Pelny(f"większe albo co piąte wydanie ({ref.removeprefix('refs/tags/')})")
    if ref != "refs/heads/main" and not ref.startswith("refs/tags/"):
        raise Pelny(f"gałąź {ref}")

    if zielony(os.environ["SHA"], kontekst, pr=False):
        return "nic", "ten commit jest już zielony", []
    dociagnij(os.environ["SHA"])
    przodkowie = git("rev-list", "--first-parent", f"--max-count={PRZODKOWIE + 1}", "HEAD").split()[1:]
    baza = next((c for c in przodkowie if zielony(c, kontekst, pr=False)), None)
    if not baza:
        raise Pelny(f"brak zielonego commita wśród {len(przodkowie)} poprzednich")
    lista = roznice(baza)
    if baza == przodkowie[0] and jest("rev-parse", "-q", "--verify", "HEAD^2"):
        galaz = git("rev-parse", "HEAD^2")
        if git("rev-parse", "HEAD^{tree}") == git("rev-parse", f"{galaz}^{{tree}}") and zielony(galaz, kontekst, pr=True):
            return "nic", "zielony PR sprawdził dokładnie to drzewo", lista
    return "wybor", f"zmiany od ostatniego zielonego commita {baza[:9]}", lista


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--kontekst", required=True, help="nazwa workflowu i zadania w statusie commita, np. 'ci / build'")
    p.add_argument("--lista", required=True, help="plik na zmienione ścieżki")
    arg = p.parse_args()
    try:
        tryb, powod, lista = zakres(arg.kontekst)
        if tryb == "wybor" and not lista:
            raise Pelny("pusta lista zmian")
    except (Pelny, KeyError, subprocess.TimeoutExpired) as blad:
        tryb, powod, lista = "pelny", str(blad), []
    with open(arg.lista, "w", encoding="utf-8") as plik:
        plik.writelines(f"{s}\n" for s in lista)
    print(f"Zakres: {tryb} ({powod}), zmienionych plików: {len(lista)}", file=sys.stderr)
    print(f"tryb={tryb}")


if __name__ == "__main__":
    main()
