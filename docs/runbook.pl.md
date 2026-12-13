# Runbook operatora (po polsku)

Ten przewodnik prowadzi od zera do działającej aplikacji. Wszystkie komendy odpowiadają plikom w
`deploy/homelab/`. **To konwencje repozytoriów, które sprawdzasz podczas wdrożenia**: nic tutaj nie
zostało uruchomione na Twoim klastrze. Zamień `habits.example.com` na swoją domenę, `REPLACE_OWNER`
na właściciela GHCR, a `REPLACE_WITH_FULL_COMMIT_SHA` na pełny SHA zbudowanego obrazu.

Zasada: **jedna droga wejścia, żadnej drugiej nazwy hosta bez Access**. Aplikacja i tak sama
sprawdza JWT na każdym żądaniu, więc pomyłka w trasie nie otwiera dostępu.

---

## A. Najpierw Cloudflare Access, potem trasa

### A1. Aplikacja Access z Google

1. Cloudflare **Zero Trust → Settings → Authentication → Login methods**: dodaj **Google** jako
   *jedyny* dostawca tożsamości. Nie dodawaj One-time PIN ani innych metod.
2. **Zero Trust → Access → Applications → Add an application → Self-hosted**.
   * *Application domain*: `habits.example.com`, ścieżka pusta, czyli cała domena.
   * *Identity providers*: tylko Google. Włącz *Instant Auth*, jeśli chcesz pominąć wybór dostawcy.
   * *Session duration*: np. `24 hours` (wygodniej: `7 days`). Po wygaśnięciu przeglądarka
     dostaje przekierowanie do logowania. Aplikacja pokaże wtedy komunikat „Sesja wygasła”
     i **nic nie zapisze po cichu**.
3. **Policy**: jedna reguła *Allow*, warunek *Emails* = dokładnie dwa Twoje adresy Google.
   Nie używaj „Emails ending in @gmail.com”, reguły domenowej, *Bypass*, *Service Auth* ani
   „Everyone”.
4. Wylogowanie: `https://habits.example.com/cdn-cgi/access/logout`.
5. Cache: aplikacja wysyła `Cache-Control: private, no-store` dla treści prywatnych. W
   **Caching → Cache Rules** upewnij się, że nie ma reguły „Cache everything” dla tej domeny.

### A2. Gdzie są dane potrzebne aplikacji

* **Team domain**: Zero Trust → **Settings → Custom Pages** (pole *Team domain*), w postaci
  `<zespol>.cloudflareaccess.com`.
* **AUD (Application Audience Tag)**: Zero Trust → Access → Applications → Twoja aplikacja →
  **Overview** → *Application Audience (AUD) Tag*. To ciąg ok. 64 znaków szesnastkowych.

Nazwa hosta musi być **identyczna** w: aplikacji Access, rekordzie DNS, `APP_BASE_URL`,
`httproute.yaml` i pliku nginx.

### A3. Droga repozytoriów: Cloudflare → homelab-nginx → Cilium Gateway → HTTPRoute → Service

1. `deploy/homelab/nginx/habits.example.com.conf` skopiuj do
   `homelab-nginx/nginx/sites/<twoja-domena>.conf`. Dopasuj ścieżki certyfikatu i nazwę upstreamu
   (`k8s_gateway_http`) do istniejącej strony (np. `secret-santa`). Plik już blokuje publicznie
   `/healthz`, `/readyz` i `/metrics`.
2. W Cloudflare ustaw tryb SSL/TLS **Full (strict)** (certyfikat origin musi obejmować domenę).
3. Rekord DNS: **proxied** (pomarańczowa chmurka) wskazujący na ten sam origin co inne strony.
4. Sprawdź składnię: `nginx -t` przez istniejący proces wdrożeniowy `homelab-nginx`.
5. `httproute.yaml` (parentRef `main` w `kube-system`) jest już w paczce.

### A4. Alternatywa: istniejący Cloudflare Tunnel

Jeśli Twój connector widzi Service, wskaż mu
`http://better-every-day.better-every-day.svc.cluster.local:80` i zachowaj publiczny Host. Wtedy:
**usuń** `httproute.yaml` z `kustomization.yaml` oraz plik nginx. Jeśli connector dociera tylko do
Gatewaya, użyj trasy z A3. Zablokuj także tutaj ścieżki `/healthz`, `/readyz`, `/metrics`
(np. regułą w Cloudflare WAF: *URI Path in {…}* → *Block*). Nie zakładaj, że connector jest we
GitOps i nie twórz drugiego tunelu.

Opcjonalne ograniczenia sieciowe (po Twojej stronie, `NetworkPolicy` nie filtruje po FQDN):
ruch przychodzący tylko z Gatewaya i kubeleta, Prometheus do portu 8000, wyjście do DNS,
HTTPS do `<zespol>.cloudflareaccess.com` (klucze JWKS) i OTLP/HTTP do kolektora na porcie 4318.

---

## B. GitOps i sekrety

### B1. Skopiuj paczkę i sprawdź klaster

```bash
kubectl -n kube-system get gateway main     # tylko droga przez Gateway
kubectl get storageclass longhorn

cp -r deploy/homelab/app/ <homelab-gitops>/apps/shared-apps/better-every-day/
cd <homelab-gitops>/apps/shared-apps/better-every-day
```

W `kustomization.yaml` i `httproute.yaml` zamień: `habits.example.com`, `REPLACE_OWNER`,
`REPLACE_WITH_FULL_COMMIT_SHA` (w `deployment.yaml` zostaw `image:` bez tagu, tag ustawia
`images[].newTag`). Następnie wyrenderuj lokalnie:

```bash
kubectl kustomize .       # oczekiwane: ConfigMap, Service, PVC, Deployment, HTTPRoute; brak Secret
```

### B2. Sekret (ręcznie, nigdy w Git)

```bash
umask 077
cp secrets.example.yaml secrets.local.yaml   # *.local.yaml jest w .gitignore
openssl rand -hex 32                          # wynik wpisz jako APP_SECRET_KEY
"$EDITOR" secrets.local.yaml                  # team domain, AUD, dwa adresy, klucz
kubectl apply -f secrets.local.yaml           # tworzy namespace i Secret
shred -u secrets.local.yaml 2>/dev/null || rm -f secrets.local.yaml
```

Aplikacja **nie wystartuje** z wartością zastępczą (`REPLACE_ME`, `example.`), z krótkim kluczem,
z `http://` w produkcji, z więcej niż dwoma adresami ani z `DEV_AUTH_ENABLED`.
Po zmianie sekretu zrestartuj aplikację: `kubectl -n better-every-day rollout restart deploy/better-every-day`
(sekrety nie zmieniają hasha ConfigMapy, więc same nie wywołają wdrożenia).

Prywatny pakiet GHCR: utwórz `ghcr-pull` (patrz komentarz w `secrets.example.yaml`, token z uprawnieniem
`read:packages`) i odkomentuj `imagePullSecrets` w `deployment.yaml`.

### B3. AppProject i Application

1. W `bootstrap/projects/projects.yaml` dodaj wpis z `deploy/homelab/argocd/project-destination.yaml`
   do `spec.destinations` projektu `shared-restricted-projects`. **Nie luzuj** jego zakazów:
   w paczce nie ma Secretu, ServiceAccount, Role, RoleBinding, NetworkPolicy, ResourceQuota ani
   LimitRange (Secret powstaje ręcznie).
2. Skopiuj `deploy/homelab/argocd/application.yaml` do `bootstrap/applications/better-every-day.yaml`
   i ustaw SSH URL repozytorium GitOps zatwierdzony w projekcie. `root-bootstrap` znajdzie plik
   rekurencyjnie. Zrób PR, przejrzyj i zmerguj (bez ręcznego `kubectl apply` obciążenia).

### B4. Obraz

Obraz buduje workflow `.github/workflows/image.yaml`: PR tylko buduje, a push do `main` (po
zatwierdzeniu w środowisku `release`, jeśli je skonfigurujesz) publikuje
`ghcr.io/<wlasciciel>/better-every-day:<pełny-sha>` bez tagu `latest`. Podsumowanie zadania pokazuje
SHA i digest. Lokalnie to samo:

```bash
docker build -t ghcr.io/<wlasciciel>/better-every-day:$(git rev-parse HEAD) .
```

Wpisz **pełny SHA** w `images[].newTag`. To Ty wybierasz, który build jest wdrożony.

### B5. Opcjonalnie: Image Updater

`deploy/homelab/argocd/image-updater.yaml` sprawia, że **każdy nowy build z `main` wdraża się sam**,
bez przeglądu. Domyślnie go nie włączaj. Jeśli włączysz: skopiuj do
`infrastructure/argocd/image-updaters/better-every-day.yaml` i dopisz do
`infrastructure/argocd/kustomization.yaml`. Wstrzymanie: usuń plik z Git lub
`kubectl -n argocd delete imageupdater better-every-day`. Przed rollbackiem lub migracją usuń
nadpisanie, które zapisał updater, i przypnij SHA w Git:

```bash
kubectl -n argocd patch application better-every-day --type json \
  -p '[{"op":"remove","path":"/spec/source/kustomize/images"}]'
```

---

## C. Sprawdź, potem otwórz trasę

### C1. Stan klastra

```bash
kubectl -n better-every-day get pods,pvc,svc
kubectl -n better-every-day rollout status deploy/better-every-day
kubectl -n better-every-day logs deploy/better-every-day --tail=50
kubectl -n better-every-day describe httproute better-every-day   # tylko Gateway: Accepted / ResolvedRefs
```

Oczekujesz: PVC `Bound`, jeden pod `Ready`, w logach `migration_done` i `startup` z `outcome":"ready"`.

### C2. Utwórz obie osoby (jednorazowo)

Aplikacja wpuszcza tylko osoby utworzone jawnie (to druga blokada obok Access):

```bash
kubectl -n better-every-day exec deploy/better-every-day -- \
  python -m app.cli provision-users --email ja@gmail.com --name Ala --email ona@gmail.com --name Bartek
kubectl -n better-every-day exec deploy/better-every-day -- python -m app.cli list-users
```

Adresy muszą występować w `ALLOWED_EMAILS`. Polecenie jest idempotentne.

### C3. Test bez Access (port-forward)

```bash
kubectl -n better-every-day port-forward svc/better-every-day 18080:80
# w drugim terminalu:
curl -i -H 'Host: habits.example.com' http://127.0.0.1:18080/          # oczekiwane: 401 (brak JWT)
curl -i http://127.0.0.1:18080/readyz                                  # oczekiwane: 200 "ready"
curl -i http://127.0.0.1:18080/healthz                                 # oczekiwane: 200
curl -i -H 'Host: obcy.example.org' http://127.0.0.1:18080/            # oczekiwane: 400
```

### C4. Po włączeniu trasy

1. Wejdź na `https://habits.example.com`: pojawia się logowanie Access (Google).
2. Zaloguj się oboje, każde na swoim adresie. Trzecie konto Google musi zostać odrzucone.
3. Wyloguj: `https://habits.example.com/cdn-cgi/access/logout`.
4. Zapisz jedno wykonanie i je cofnij. Sprawdź, że druga osoba nie widzi Twoich notatek ani
   prywatnych nawyków.
5. Restart: `kubectl -n better-every-day rollout restart deploy/better-every-day`: dane zostają.
6. **Ślad**: w Tempo/SigNoz szukaj `service.name=better-every-day`. Przez nginx powinien być
   wspólny ślad z `homelab-nginx`. Skopiuj `trace_id` z logu (`kubectl logs`) i znajdź ten sam ślad.
7. **Prometheus**: sprawdź cel (scrape) usługi `better-every-day` i zapytanie
   `sum by (route, status_class) (rate(bed_http_requests_total[5m]))`.

Typowe odpowiedzi: `401 Sesja wygasła` = brak lub zły JWT (Access wygasł lub zła domena/AUD);
`403 Brak dostępu` = adres spoza listy lub osoba nieutworzona (C2); `400` = zły nagłówek Host.

---

## D. Kopie zapasowe, odtwarzanie, aktualizacje

Replikacja Longhorn i adnotacje Argo CD **nie są kopią zapasową**. Trzymaj sprawdzone kopie
poza PVC i poza klastrem.

### D1. Kopia z działającego poda (`kubectl exec`, bez TTY)

```bash
set -euo pipefail
ts=$(date -u +%Y%m%dT%H%M%SZ)
tmp=$(mktemp "$HOME/bed-${ts}.XXXXXX")
kubectl -n better-every-day exec deploy/better-every-day -- \
  python -m app.cli backup --to - > "$tmp"          # logi idą na stderr, dane na stdout
python3 - "$tmp" <<'PY'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
assert c.execute("pragma integrity_check").fetchone()[0] == "ok", "integrity"
assert c.execute("pragma foreign_key_check").fetchall() == [], "foreign keys"
print("verified, schema", c.execute("select version_num from alembic_version").fetchone()[0])
PY
mv "$tmp" "$HOME/backups/better-every-day-${ts}.sqlite3"   # nazwa ostateczna dopiero po weryfikacji
```

Polecenie odmawia zapisu binarnych danych na terminal (`-t`). Kopia w samym podzie (jako plik na `/data`):
`kubectl exec deploy/better-every-day -- python -m app.cli backup --to /data/backups/reczna.sqlite3 --keep 5`
(chroni przed złą migracją, **nie** przed utratą wolumenu).

Szyfrowanie i retencja: zaszyfruj zanim kopia opuści Twoją kontrolę (`age -r <klucz> plik`),
trzymaj np. 14 dziennych, 8 tygodniowych i 12 miesięcznych. Opcjonalnie Restic lub Kopia
(szyfrują domyślnie). Nie dodawaj CronJoba w klastrze: pod z drugim mountem wolumenu RWO może nie wystartować.
**Co kilka miesięcy odtwórz kopię na próbę.**

### D2. Odtwarzanie (po awarii, usunięciu PVC, migracji klastra)

1. **Zatrzymaj zapisy przez GitOps**: w Git ustaw `replicas: 0` w `deployment.yaml` i zmerguj (inaczej
   self-heal uruchomi aplikację). Poczekaj, aż wolumen zostanie zwolniony.
2. Przywróć do **świeżego** PVC w odizolowanym procesie serwisowym: ten sam obraz, bez aplikacji,
   bez sekretów i bez portów (`deploy/homelab/app/maintenance-pod.example.yaml`; ustaw w nim owner i SHA).
   Polecenia `verify` i `restore` z `--db` **nie wymagają** konfiguracji aplikacji (sprawdzone w obrazie).

   ```bash
   kubectl apply -f maintenance-pod.example.yaml
   kubectl -n better-every-day wait --for=condition=Ready pod/better-every-day-maintenance --timeout=120s
   # wyślij kopię na wolumen (bez tar, strumieniem):
   kubectl -n better-every-day exec -i better-every-day-maintenance -- \
     sh -c 'cat > /data/incoming.sqlite3' < ~/backups/<kopia>.sqlite3
   kubectl -n better-every-day exec better-every-day-maintenance -- \
     python -m app.cli verify /data/incoming.sqlite3
   kubectl -n better-every-day exec better-every-day-maintenance -- \
     python -m app.cli restore /data/incoming.sqlite3 --db /data/better-every-day.sqlite3 --force
   kubectl -n better-every-day exec better-every-day-maintenance -- rm /data/incoming.sqlite3
   kubectl -n better-every-day delete pod better-every-day-maintenance
   ```

   `restore` odmawia, gdy kopia nie przechodzi weryfikacji lub gdy baza jest w użyciu, usuwa
   przestarzałe pliki `-wal`/`-shm` i ustawia uprawnienia `0600`. Plik trafia do `/data` jako
   użytkownik 10001, więc właściciel się zgadza. (Komendy `kubectl` z tego kroku nie były
   uruchamiane na klastrze: samo `verify`/`restore` zostało sprawdzone w kontenerze z tym obrazem.)
3. Przywróć `replicas: 1` w Git. Sprawdź `/readyz`, zaloguj się, obejrzyj historyczne wyniki
   i zapisz jedno wykonanie.

### D3. Aktualizacja

1. Zrób kopię poza PVC (D1) i przejrzyj migracje (`migrations/versions/`).
2. Wpisz nowy pełny SHA w `images[].newTag`, PR, merge.
3. Aplikacja sama tworzy zweryfikowaną migawkę `pre-upgrade-*` w `/data/backups` i dopiero potem
   migruje. Wersja z nowszym schematem bazy **odmówi startu** zamiast uszkodzić dane.
4. Sprawdź: `rollout status`, logi (`migration_done`), `/readyz`, dane.
5. Rollback samego obrazu jest bezpieczny tylko wtedy, gdy schemat się nie zmienił. W przeciwnym razie
   odtwórz kopię z kroku 1 (D2) i pogódź się z utratą zapisów po jej wykonaniu.

### D4. Eksport osobisty

W aplikacji: Ustawienia → Eksport (CSV z historią i JSON). Z linii poleceń:
`kubectl exec deploy/better-every-day -- python -m app.cli export-user --email ja@gmail.com --format json > moje.json`.

### D5. Rotacje

* `APP_SECRET_KEY`: zmień w Secret, zrestartuj. Skutek: każdy odświeża stronę raz.
* Zmiana adresu Google osoby: `ALLOWED_EMAILS` + `python -m app.cli rebind-user --email <stary> --yes`,
  potem pierwsze logowanie wiąże nową tożsamość.
* Zmiana AUD lub team domain: zaktualizuj Secret i zrestartuj.

### D6. Migracja `0002` (ikony, linki, nawyki „rzucam”)

Migracja tylko dodaje cztery kolumny do `habits` (`kind`, `icon`, `link_url`, `link_label`) poleceniem
`ALTER TABLE ADD COLUMN`, każdą z wartością domyślną. Istniejące nawyki stają się nawykami typu
„buduję”, bez ikony i linku. Żadna tabela nie jest przebudowywana, żaden wiersz nie jest zmieniany
ani usuwany. Jak każda migracja startuje dopiero po zweryfikowanej migawce `pre-upgrade-*` (D3).
