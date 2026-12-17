# ADR-0019 — Contrats applicatifs des agents et frontières SDD / Human Approval / Workflow

- **Statut** : Accepté (M2)
- **Date** : 2026-12-17

## Contexte

Les futurs agents doivent produire et consulter des artefacts SDD, mais ne doivent pas écrire directement dans la persistance, ni modifier des politiques/schémas, ni approuver. Les approbations humaines et les transitions de workflow ont des propriétaires distincts. Il faut définir les contrats d'utilisation, les permissions par rôle et les frontières, sans implémenter d'agents ni d'orchestrateur en M2.

## Décision

- **Services applicatifs explicites uniquement** pour les agents : `CreateArtifact`/`ProposeArtifactVersion`, `SubmitForValidation`, `RequestArtifactApproval`, `RecordExternalReference`, `AddTraceLink`/`RetractTraceLink`, et requêtes de lecture/traçabilité/obsolescence. Aucun accès direct aux tables ni au content store.
- Chaque commande porte acteur (`AgentActor`/`HumanActor`), provenance, `correlationId`, `idempotencyKey` et `expectedVersion` pour les mutations ; la matrice de producteurs par type/rôle est appliquée côté application (refus par défaut) et les changements de matrice passent par une nouvelle version de `ArtifactTypeDefinition`/profil, jamais par un contenu d'artefact.
- **Interdits agents** : approuver/révoquer, promouvoir `VALIDATED`/`APPROVED`, valider la conformité finale, modifier schémas/règles/profils/politiques, écrire hors scope ou supprimer des liens.
- **Human Approval** reste propriétaire des demandes, décisions, authentification, expiration et révocation ; le moteur consomme des décisions liées au hash exact, stocke des `ApprovalBinding` et invalide l'utilisabilité en cas d'expiration/révocation.
- **Workflow** reste propriétaire de ses états et transitions. Le moteur émet des événements versionnés via l'outbox (`ArtifactVersionCreated`, `ValidationCompleted`, `ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`, `ExternalReferenceLinked`) et ne lit ni ne modifie jamais `WorkflowRun`.
- `POLICY_AUTO` est réservé aux types/profils explicitement configurés ; les artifacts normatifs sont `HUMAN` par défaut.

## Alternatives considérées

1. **Accès direct des agents à la base/au stockage** : simple pour un prototype, mais viole l'hexagonal, l'audit et le contrôle d'accès ; rejeté.
2. **Moteur d'approbation intégré au SDD Engine** : dupliquerait Human Approval, l'authentification et la révocation ; rejeté.
3. **Approbation d'artefact = transition de workflow** : confondrait deux responsabilités, empêcherait la réutilisation des artefacts hors workflow et rendrait l'audit ambigu ; rejeté.
4. **Événements sans outbox (publication synchrone)** : risque de perte/duplication et couplage temporel ; écarté au profit de l'outbox M0.
5. **Permissions uniquement documentées** : insuffisant ; la matrice est appliquée dans les services applicatifs et testée.

## Conséquences

**Positives**
- Frontière nette entre spécification, approbation humaine et orchestration.
- Contrôles d'accès, provenance et idempotence systématiques ; audit complet.
- Les agents restent remplaçables et testables avec des fakes de services.

**Négatives / risques**
- Plus de cérémonie pour les agents (provenance, clés d'idempotence, version attendue).
- Les événements asynchrones imposent aux consommateurs (orchestrateur à venir) d'être idempotents.
- La matrice de permissions devra évoluer avec les rôles réels (à tester à chaque version).

## Références

- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`ADR-0002`](0002-orchestrateur-deterministe.md)
- [`ADR-0006`](0006-approbations-humaines-conditionnelles.md)
- [`ADR-0012`](0012-ingestion-github-webhooks-outbox.md)
