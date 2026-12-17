# Roadmap SpecFlow

Vue synthétique des jalons. La roadmap est indicative : chaque milestone fait l'objet d'une proposition OpenSpec et d'une validation explicite avant implémentation.

| Milestone | Périmètre | Statut | Références |
|---|---|---|---|
| **M0 — Architecture & cadrage** | Vision, domaine, architecture hexagonale, machine à états, ADR, gouvernance, observabilité | ✅ Terminé et archivé | `openspec/changes/archive/2026-12-17-m0-architecture-cadrage/`, ADR-0001 à 0011 |
| **M1 — GitHub Integration** | Réception sécurisée des webhooks GitHub, activation des Issues, persistance idempotente, outbox `WorkflowRequested.v1` | ✅ Implémenté et testé ; archivage OpenSpec en attente de revue | `openspec/changes/m1-github-integration/`, ADR-0012 à 0014, `docs/architecture/github-integration.md` |
| **M2 — Production SDD Engine** | Cadrage du moteur SDD : artefacts canoniques, cycle de vie, validation multi-niveaux, traçabilité, approbations liées au hash, contrats agents | 📝 Cadrage en revue (aucun code) | `openspec/changes/m2-production-sdd-engine/`, ADR-0015 à 0019, `docs/architecture/sdd-engine.md`, `docs/specifications/sdd-artifacts.md` |
| **Suite (non cadrée)** | Implémentation M2 ; puis orchestration du workflow (consommation de `WorkflowRequested.v1`, machine à états), runtime d'agents et outils, intégration Human Approval/Quality/PR | ⏳ À planifier après validation M2 | — |

## Dépendances entre jalons

- M1 produit `WorkflowRequested.v1` ; l'orchestrateur futur le consommera de façon idempotente.
- M2 définit le moteur que les agents utiliseront via des services applicatifs ; aucune implémentation d'agent ou d'orchestrateur n'est anticipée.
- Prérequis ouverts à trancher avant l'implémentation M2 : OQ-03 (stockage objet), OQ-04 (authentification des approbateurs), OQ-05 (seuils/approbations), OQ-06 (rétention) ; OQ-17 à OQ-20 concernent la mise en œuvre détaillée du moteur.

## Règle de progression

Aucun milestone n'est déclaré terminé sans : exigences testables validées (`openspec validate --strict`), tests et contrôles qualité au vert, documentation à jour, et revue humaine du périmètre précédent. Voir [`docs/architecture/open-questions.md`](architecture/open-questions.md).
