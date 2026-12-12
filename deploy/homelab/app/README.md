# Better Every Day: paczka dla homelab (Kustomize)

Samodzielny katalog, który kopiujesz do `homelab-gitops/apps/shared-apps/better-every-day/`.
Renderuje się po skopiowaniu i nie odwołuje się do repozytorium aplikacji.

| Plik | Rola |
|---|---|
| `kustomization.yaml` | namespace, zasoby, generowany (haszowany) ConfigMap, `images[].newTag` |
| `deployment.yaml` | 1 replika, `Recreate`, non-root 10001, root FS tylko do odczytu, `/tmp` jako ograniczony emptyDir, sondy, Downward API i `OTEL_RESOURCE_ATTRIBUTES` |
| `service.yaml` | ClusterIP `80 → http (8000)`, adnotacje Prometheusa |
| `pvc.yaml` | `better-every-day-data`, `longhorn`, `ReadWriteOnce`, `2Gi`, `Delete=false,Prune=false` |
| `httproute.yaml` | tylko droga Gateway (usuń przy Cloudflare Tunnel) |
| `secrets.example.yaml` | **ręczny** szkielet Secretu, poza listą zasobów |

## Co zamienić przed użyciem

1. `habits.example.com` w `kustomization.yaml` (`APP_BASE_URL`) i `httproute.yaml`.
2. `REPLACE_OWNER` (właściciel GHCR) w `kustomization.yaml` i `deployment.yaml`.
3. `REPLACE_WITH_FULL_COMMIT_SHA` pełnym SHA zbudowanego obrazu. Tag z wartością zastępczą celowo
   nie istnieje: wdrożenie nie uruchomi „czegoś” przypadkiem.
4. Opcjonalnie rozmiar PVC (`2Gi`) i limity zasobów (start: 50m/128Mi, limity 500m/512Mi, do
   dostrojenia po pomiarach).

Kroki i komendy: **`docs/runbook.pl.md`** w repozytorium aplikacji.

## Pamiętaj

* Nigdy nie zwiększaj `replicas` powyżej 1 (SQLite ma jednego pisarza). `ReadWriteOnce` pozwala dwóm
  podom działać na tym samym węźle, więc jednego pisarza pilnujesz operacyjnie.
* Ręczne usunięcie PVC może zniszczyć dane. Adnotacje Argo CD chronią tylko przed synchronizacją.
* Zmiana wartości w generowanym ConfigMapie zmienia jego nazwę (hash) i **automatycznie** wdraża nową wersję.
  Zmiana Secretu nie: zrestartuj Deployment.
