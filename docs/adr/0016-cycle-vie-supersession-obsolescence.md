# ADR-0016 — Cycle de vie des artefacts, supersession et propagation d'obsolescence

- **Statut** : Accepté (M2)
- **Date** : 2026-12-17

## Contexte

Les artefacts SDD sont approuvés par des humains et servent de base à des tâches, du code et des tests. Une modification après approbation ne doit jamais altérer ce qui a été approuvé, et un changement en amont peut rendre obsolètes les artefacts dépendants. Les états M0 (`DRAFT`, `VALIDATED`, `APPROVED`, `SUPERSEDED`, ainsi que `PENDING_APPROVAL`/`REJECTED` dans la documentation) doivent être clarifiés sans casser les exigences existantes.

## Décision

- Cycle de vie canonique : **`DRAFT → VALIDATED → APPROVED → SUPERSEDED`**. `PENDING_APPROVAL` et `REJECTED` sont des états de demande/décision dans `Human Approval`, pas des statuts de l'artefact.
- Une validation échouée ou `NEEDS_REVIEW` laisse la version en `DRAFT` ; un rejet d'approbation laisse la version `VALIDATED` non approuvée.
- `VALIDATED → APPROVED` : via décision humaine liée au hash exact (`HUMAN`, via Human Approval), décision de politique tracée (`POLICY_AUTO`), ou jamais pour `NOT_APPLICABLE` (`ValidationReport`).
- Toute révision crée une nouvelle version immuable (`supersedes`) ; un contenu identique réutilise la version existante. Une version approuvée n'est jamais modifiée.
- Une nouvelle version brouillon ne rétrograde pas la version approuvée courante. Quand la nouvelle version devient `APPROVED`, l'ancienne passe atomiquement `SUPERSEDED` et les dépendants directs sont marqués **`STALE`** (fraîcheur dérivée) sans réécrire leur contenu ni leur historique.
- Les versions `STALE` sont exclues de la conformité et des usages réglementés tant qu'une nouvelle version fraîche n'est pas validée/approuvée.
- L'expiration ou la révocation d'une décision invalide la `ApprovalBinding` (`EXPIRED`/`REVOKED`/`INVALIDATED`) ; la version reste dans l'historique mais n'est plus utilisable (`approval_valid=false`).

## Alternatives considérées

1. **Modification en place avec historique** : contredit l'immuabilité et l'approbation liée au hash ; rejeté.
2. **`SUPERSEDED` dès la création du brouillon** : rendrait la version approuvée indisponible pendant la rédaction d'une révision et contredirait la continuité de service ; rejeté.
3. **Invalider en cascade le contenu/statut des dépendants** : destructif et peu lisible ; préféré un état dérivé `STALE` avec événement et obligation de rafraîchissement.
4. **Réutiliser une approbation après modification** : viole le lien au hash et la gouvernance ; rejeté.

## Conséquences

**Positives**
- Intégrité de ce qui a été approuvé et traçabilité complète des remplacements.
- Propagation explicite et auditable de l'obsolescence.
- Frontière nette avec Human Approval et continuité de la version approuvée.

**Négatives / risques**
- Propagations fréquentes si les amonts changent : nécessite une UX claire et des requêtes d'impact.
- Les dépendants doivent être rafraîchis par une nouvelle version (coût de validation/réapprobation).
- La distinction `statut historique` / `fraîcheur` / `validité d'approbation` doit être bien comprise et outillée.

## Références

- [`docs/specifications/sdd-artifacts.md`](../specifications/sdd-artifacts.md)
- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`ADR-0005`](0005-artefacts-sdd-immuables.md), [`ADR-0006`](0006-approbations-humaines-conditionnelles.md)
