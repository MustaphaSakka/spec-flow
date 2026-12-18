# Intégration GitHub App — Configuration et sécurité (M1)

Ce document décrit la configuration de la GitHub App et du webhook nécessaires au module `github_integration` (ADR-0008, ADR-0012). M1 couvre la **réception** des webhooks et la vérification d'identité ; aucun appel sortant à l'API GitHub n'est effectué en M1.

## 1. GitHub App

| Paramètre | Valeur M1 | Justification |
|---|---|---|
| Permissions — Issues | `Issues: Read-only` | Lire les événements d'Issue reçus ; aucune écriture GitHub en M1 |
| Permissions — Metadata | `Metadata: Read-only` | Requis par GitHub pour toute App |
| Permissions — Contents | **aucune** | Aucun accès au code en M1 |
| Permissions — Pull requests | **aucune** | Aucune PR en M1 ; jamais de fusion (ADR-0008) |
| Permissions — Administration / Workflows / Secrets | **aucune** | Moindre privilège |
| Événements souscrits | `issues` uniquement | Seul type traité en M1 |
| Webhook | Actif, URL `https://<host>/webhooks/github`, `Content type: application/json` | Contrat HTTP M1 |
| Secret de webhook | Généré par GitHub, stocké dans le gestionnaire de secrets | Vérification HMAC |
| Installation | Sur les dépôts autorisés uniquement | Vérification contre le registre |

Les dépôts autorisés sont déclarés dans `registered_repositories` (seed/configuration en M1) avec l'identifiant d'installation (`installation_id`), le nom complet, la branche par défaut, le label d'activation (`specflow` par défaut) et la version de politique. Un événement d'un dépôt absent du registre, inactif ou d'une installation incohérente est refusé (`403`).

## 2. En-têtes et vérification de signature

En-têtes GitHub exploités :

| En-tête | Rôle | Contrôle |
|---|---|---|
| `X-Hub-Signature-256` | `sha256=<hex>` — HMAC-SHA-256 du **corps brut** avec le secret | Requis, format strict, comparaison à temps constant (`hmac.compare_digest`) |
| `X-GitHub-Event` | Type d'événement | Requis ; `issues` traité, autre événement ignoré après vérification |
| `X-GitHub-Delivery` | Identifiant unique de livraison (UUID GitHub) | Requis ; clé d'idempotence |
| `X-GitHub-Hook-Installation-Target-Type` | Type de cible (`integration`) | Vérifié s'il est présent ; doit valoir `integration` |
| `X-GitHub-Hook-Installation-Target-ID` | Identifiant de l'application cible | Comparé à `GITHUB_APP_ID` si configuré ; incohérence → `403` |
| `Content-Type` | `application/json` | Requis ; sinon `415` |
| `traceparent` | Corrélation W3C (optionnel) | Repris dans la trace/logs ou généré |

Ordre obligatoire : contrôle taille/Content-Type → **vérification de signature sur le corps brut** → parsing Pydantic → politique → persistance. Une signature absente, malformée ou invalide donne `401` sans parsing ni écriture.

### Rotation du secret webhook

1. Générer un nouveau secret dans la GitHub App (GitHub permet un secret actif à la fois ; planifier une fenêtre de rotation).
2. Configurer l'ancien secret dans `GITHUB_WEBHOOK_SECRET_PREVIOUS` et le nouveau dans `GITHUB_WEBHOOK_SECRET` (redéploiement).
3. Mettre à jour le secret côté GitHub : les nouvelles livraisons sont signées avec le nouveau secret ; les livraisons en cours signées avec l'ancien restent acceptées.
4. Après une période de grâce (dépassement de la fenêtre de retry GitHub), retirer `GITHUB_WEBHOOK_SECRET_PREVIOUS`.
5. Auditer les rejets de signature ; ne jamais journaliser les valeurs de secrets.

Le secret courant est obligatoire au démarrage : sans lui, SpecFlow refuse de démarrer. Les secrets sont fournis via environnement en M1 (port `SecretProvider`) et jamais committés.

## 3. Événements et activation

- Événement traité : `issues`.
- Actions déclenchant une évaluation d'activation : `opened`, `labeled`, `reopened`.
- Activation : Issue `open`, dépôt enregistré actif, installation/application conformes, **label d'activation présent** (défaut `specflow`, configurable par dépôt).
- Autres événements/actions : vérifiés et enregistrés comme `ignored` (sauf non-conformité dépôt → `403`), sans intake ni outbox.
- Idempotence : `X-GitHub-Delivery` unique ; un seul intake par `(repository_id, issue_number)` ; doublons → `202 duplicate` sans second événement.

## 4. Réponses et comportement en cas d'erreur

GitHub considère un webhook comme livré sur toute réponse `2xx` et réessaie sur `5xx` (pas sur `4xx`). SpecFlow répond :

| Code | Situation | Retry GitHub |
|---|---|---|
| `202` | Signé, valide, traité (`accepted`, `duplicate`, `ignored`) | Non nécessaire |
| `400` | En-têtes requis manquants/malformés ou payload invalide | Non |
| `401` | Signature absente/malformée/invalide | Non |
| `403` | Dépôt non autorisé, installation/application incohérente | Non |
| `413` | Corps trop volumineux | Non |
| `415` | Type de contenu non JSON | Non |
| `500` | Erreur interne/transitoire (transaction annulée) | Oui (recommandé) |

Les corps de réponse sont génériques et ne divulguent ni secret ni détail interne. Les refus de sécurité sont journalisés avec corrélation (`delivery_id`, `trace_id`) sans contenu.

## 5. Configuration d'exécution (M1)

| Variable | Obligatoire | Description |
|---|---|---|
| `DATABASE_URL` | Oui | Connexion PostgreSQL (schéma `github_integration`) |
| `GITHUB_WEBHOOK_SECRET` | Oui | Secret courant de vérification HMAC |
| `GITHUB_WEBHOOK_SECRET_PREVIOUS` | Non | Secret précédent pendant une rotation |
| `GITHUB_APP_ID` | Non (recommandé) | Identifiant de l'App ; comparé à l'en-tête cible s'il est fourni |
| `WEBHOOK_MAX_BODY_BYTES` | Non | Limite de corps, défaut 1 048 576 octets |
| `GITHUB_REPOSITORIES_JSON` | Non (seed) | Liste JSON des dépôts autorisés consommée par le seed (`python -m specflow.bootstrap.seed_repositories`) ; sans API d'administration en M1 |

Format du seed (`GITHUB_REPOSITORIES_JSON`) : tableau d'objets `{repository_id, installation_id, full_name, default_branch?, activation_label?, active?, policy_version?}`. L'upsert est idempotent par `repository_id` et alimente `github_integration.registered_repositories`.

Les secrets doivent être injectés par le gestionnaire de secrets ou l'environnement de déploiement, jamais présents dans le dépôt, les logs, l'outbox ou les réponses.

## 6. Préparation des phases suivantes

- M2 consommera l'outbox `WorkflowRequested.v1` pour créer les `WorkflowRun` (aucune API GitHub requise pour cela).
- Les permissions GitHub d'écriture (branches, commits, Pull Requests) seront ajoutées en M2/M3 avec les mêmes principes : GitHub App, jetons d'installation courts, moindre privilège, aucune permission de fusion (ADR-0008).
- La clé privée de la GitHub App ne sera nécessaire que pour les appels sortants ultérieurs ; elle sera gérée par le même `SecretProvider`.


## 7. Configuration MVP-5 — GitHub App sortante (Review/PR)

- **Permissions minimales** : `Metadata: read`, `Contents: write`, `Pull requests: write`. Aucune permission d'administration, workflows, secrets, checks ou fusion. Aucune opération de fusion/fermeture/approbation de PR n'est codée.
- **Variables d'environnement** (aucune valeur par défaut, aucun secret dans le dépôt) :
  `SPECFLOW_GITHUB_APP_ID`, `SPECFLOW_GITHUB_APP_PRIVATE_KEY` (PEM, `
` littéraux acceptés) ou `SPECFLOW_GITHUB_APP_PRIVATE_KEY_PATH` (fichier hors dépôt), `SPECFLOW_GITHUB_API_URL` (défaut `https://api.github.com`, HTTPS exigé sauf boucle locale de test), `SPECFLOW_GITHUB_TIMEOUT_SECONDS`, `SPECFLOW_GITHUB_MAX_ATTEMPTS`, `SPECFLOW_GITHUB_BASE_BACKOFF_SECONDS`, `SPECFLOW_GITHUB_MAX_BACKOFF_SECONDS`, `SPECFLOW_GITHUB_JITTER_RATIO`, `SPECFLOW_GITHUB_TOKEN_REFRESH_MARGIN_SECONDS`, `SPECFLOW_GITHUB_GIT_BINARY`, `SPECFLOW_GITHUB_PUSH_TIMEOUT_SECONDS`.
- **Dépôt autorisé** : `RegisteredRepositoryConfig` exige `github_installation_id` et accepte `github_owner`/`github_repo` (cohérents avec `full_name`), `pr_base_branch` (défaut = branche par défaut), `push_remote_url` (défaut dérivé `https://github.com/<owner>/<repo>.git` ; chemin local absolu réservé aux tests) et `pr_enabled`. Un dépôt inactif/inconnu, une branche de base différente ou une branche source hors `specflow/<workflow-run-id>` est refusé.
- **Cycle recommandé** : créer une GitHub App, l'installer sur un dépôt de test dédié uniquement, télécharger la clé privée hors dépôt (permissions restreintes), injecter les variables par le gestionnaire de secrets, exécuter d'abord le mode déterministe/faux serveur, puis activer la validation réelle opt-in en lecture seule (`SPECFLOW_GITHUB_REAL_TESTS=1` avec `SPECFLOW_GITHUB_REAL_APP_ID`, `SPECFLOW_GITHUB_REAL_PRIVATE_KEY_PATH`, `SPECFLOW_GITHUB_REAL_INSTALLATION_ID`, `SPECFLOW_GITHUB_REAL_REPOSITORY`, éventuellement `SPECFLOW_GITHUB_REAL_BASE_BRANCH`) uniquement sur un dépôt explicitement autorisé. Ne jamais lancer de test réel sur un dépôt métier sans autorisation explicite.
- **Tokens** : JWT App signé RS256 (≤10 min), jeton d'installation en cache mémoire uniquement, jamais journalisé/persisté/affiché ; retiré du processus à l'arrêt. Les erreurs d'authentification/permission sont permanentes et ne sont pas rejouées.
