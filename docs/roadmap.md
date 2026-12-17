# Roadmap SpecFlow

Vue synthétique des jalons. La roadmap est indicative : chaque milestone fait l'objet d'une proposition OpenSpec et d'une validation explicite avant implémentation.

| Milestone | Périmètre | Statut | Références |
|---|---|---|---|
| **M0 — Architecture & cadrage** | Vision, domaine, architecture hexagonale, machine à états, ADR, gouvernance, observabilité | ✅ Terminé et archivé | `openspec/changes/archive/2026-12-17-m0-architecture-cadrage/`, ADR-0001 à 0011 |
| **M1 — GitHub Integration** | Réception sécurisée des webhooks GitHub, activation des Issues, persistance idempotente, outbox `WorkflowRequested.v1` | ✅ Implémenté et testé ; archivage OpenSpec en attente de revue | `openspec/changes/m1-github-integration/`, ADR-0012 à 0014, `docs/architecture/github-integration.md` |
| **M2 — Production SDD Engine** | Moteur SDD : artefacts canoniques, cycle de vie, validation multi-niveaux, traçabilité, approbations liées au hash, contrats agents | ✅ Implémenté et testé ; archivage OpenSpec en attente de revue | `openspec/changes/m2-production-sdd-engine/`, ADR-0015 à 0019, `docs/architecture/sdd-engine.md`, `docs/specifications/sdd-artifacts.md` |
| **M3 — Workflow Orchestration & Human Approval** | Event Delivery fiable (outbox/inbox/leases/fencing/DLQ/recovery), Workflow Orchestrator déterministe, Human Approval autonome, intégration SDD/workflow (extension additive M2 `ExpireApprovalBinding` acceptée) | 📝 Cadrage finalisé — validation explicite en attente (aucun code) ; livraison M3.1 puis M3.2 dépendante d'ADR-0024 | `openspec/changes/m3-workflow-orchestration-human-approval/`, ADR-0020 à 0024, `docs/architecture/event-delivery.md`, `workflow-orchestrator.md`, `human-approval.md` |
| **Suite (non cadrée)** | Runtime d'agents et outils (M4), exécution code/tests, Pull Requests, API/UI publiques | ⏳ À planifier après revue M3 | — |

## Dépendances entre jalons

- M1 produit `WorkflowRequested.v1` ; l'orchestrateur futur le consommera de façon idempotente.
- M2 définit le moteur que les agents utiliseront via des services applicatifs ; aucune implémentation d'agent ou d'orchestrateur n'est anticipée.
- M2 a été implémenté avec des choix minimaux (content store système de fichiers, passerelle d'approbation en mémoire, aucun fournisseur LLM) ; les prérequis OQ-03 (stockage objet), OQ-04 (authentification des approbateurs), OQ-05 (seuils/approbations), OQ-06 (rétention) et OQ-17 à OQ-20 restent à arbitrer pour le durcissement.

## Règle de progression

Aucun milestone n'est déclaré terminé sans : exigences testables validées (`openspec validate --strict`), tests et contrôles qualité au vert, documentation à jour, et revue humaine du périmètre précédent. Voir [`docs/architecture/open-questions.md`](architecture/open-questions.md).
