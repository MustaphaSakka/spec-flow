# ADR-0012 — Ingestion GitHub : module dédié, signature HMAC et outbox `WorkflowRequested`

- **Statut** : Accepté (M1)
- **Date** : 2026-12-17

## Contexte

SpecFlow doit recevoir des webhooks GitHub, vérifier leur authenticité, décider si une Issue déclenche un travail et préparer la création d'un `WorkflowRun` sans implémenter encore l'orchestrateur (M2). En M0, `code_repository` couvre les opérations sortantes vers GitHub (workspaces, branches, PR) et `workflow` possède la machine à états. Aucun module n'est propriétaire de l'ingestion entrante. Le contenu GitHub (titre, corps, labels) est non fiable et le traitement doit être idempotent et transactionnel.

## Décision

- Créer un module hexagonal dédié **`github_integration`** (bounded context Supporting, schéma PostgreSQL propre) responsable de la réception, de la vérification, de la validation, de l'activation, de la normalisation, de la persistance idempotente et de la préparation du workflow.
- Ordre de sécurité strict : corps brut → contrôle taille/type → **vérification HMAC SHA-256** (`X-Hub-Signature-256`, temps constant, secret courant + précédent) → décodage Pydantic strict → transaction PostgreSQL.
- Ne pas stocker le payload brut : enregistrer le hash SHA-256 du payload, le snapshot normalisé borné et le résultat de la livraison.
- Émettre un événement versionné **`WorkflowRequested.v1`** dans une table d'outbox du module, dans la même transaction que la livraison et l'intake. Aucun `WorkflowRun` n'est créé en M1 ; le dispatch/consommation appartient à M2.
- Le domaine `github_integration` reste en Python pur ; Pydantic, FastAPI et SQLAlchemy sont cantonnés aux adaptateurs.

## Alternatives considérées

1. **Placer l'ingestion dans `workflow`** : mélange transport GitHub et machine à états, rend le domaine `workflow` dépendant des formats GitHub et complique les tests. Écarté.
2. **Placer l'ingestion dans `code_repository`** : ce module est orienté opérations sortantes/workspace/PR ; l'ingestion a un modèle propre (livraisons, intakes, activation). Écarté pour éviter un module fourre-tout.
3. **Adaptateur FastAPI sans module applicatif** : rapide mais logique d'idempotence, d'activation et de transaction dispersée dans l'adaptateur, sans port ni testabilité de domaine. Écarté.
4. **Créer directement le `WorkflowRun` en M1** : limites de M1 (pas d'orchestrateur) et couplage prématuré au schéma `workflow`. Écarté au profit de l'outbox.
5. **Publier de façon synchrone vers le futur workflow** : couplage temporel et risque de perte d'événement en cas de crash ; l'outbox transactionnel M0 (ADR-0003) s'applique.

## Conséquences

**Positives**
- Frontière d'ingestion claire et testable, indépendante de l'orchestrateur.
- Sécurité vérifiée avant tout parsing ; contenu non fiable isolé.
- Atomicité livraison/intake/événement et reprise fiable via l'outbox ; M2 consommera un contrat stable.
- Responsabilités cohérentes avec les bounded contexts M0.

**Négatives / risques**
- Un module et un schéma de plus à maintenir.
- L'outbox n'a pas de dispatcheur en M1 : événement persistant sans consommateur (vérifié par test, activation en M2).
- Le payload brut n'étant pas conservé, le diagnostic fin repose sur le snapshot, le hash et les logs de motif.

## Références

- [`docs/architecture/github-integration.md`](../architecture/github-integration.md)
- [`docs/integrations/github-app.md`](../integrations/github-app.md)
- [`ADR-0003`](0003-postgresql-outbox.md)
- [`ADR-0008`](0008-github-app.md)
