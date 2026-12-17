# Spec Delta — Agent Execution (MVP)

## ADDED Requirements

### Requirement: Roster normatif des 8 agents spécialisés du MVP
Le MVP SHALL utiliser exactement les 8 agents spécialisés définis dans `docs/architecture/agents.md` — Product, Specification, Architecture, Planning, Coding, Testing, Review et PR — avec leurs responsabilités et sorties propres ; aucun agent supplémentaire, aucune fusion de responsabilités et aucune autonomie de délégation ne MUST être introduits.

#### Scenario: Sorties par agent
- **WHEN** un agent du roster MVP termine avec succès son invocation
- **THEN** sa sortie structurée correspond à son contrat : Product → `PRD`, Specification → `FUNCTIONAL_SPECIFICATION`, Architecture → `ARCHITECTURE_DOCUMENT` et `TECHNICAL_SPECIFICATION`, Planning → `IMPLEMENTATION_PLAN` et `TASK`, Coding → `CODE_CHANGE`, Testing → `TEST`/`EVIDENCE`, Review → `REVIEW_REPORT`, PR → `PULL_REQUEST`

#### Scenario: Responsabilité hors périmètre d'un agent
- **WHEN** un agent tente de produire un artefact ou d'effectuer une action hors de sa responsabilité (par exemple Product écrivant du code, Specification approuvant, Review modifiant le code, PR fusionnant une Pull Request)
- **THEN** le runtime refuse l'action, ne produit aucun effet de bord et journalise le refus

#### Scenario: Agent non autorisé à décider ou modifier le workflow
- **WHEN** un agent tente de prendre une décision d'approbation, de modifier l'état du workflow ou de contourner une porte
- **THEN** l'opération est refusée et auditée

### Requirement: Résultat structuré d'invocation et validation avant effet
Chaque invocation d'agent SHALL retourner un résultat structuré validé par le schéma versionné de son contrat, avec un statut normalisé exploitable par l'orchestrateur ; toute sortie invalide MUST être rejetée avant tout effet de bord.

#### Scenario: Résultat conforme
- **WHEN** l'agent retourne un `AgentResult` conforme au schéma de son contrat avec un statut `OK`
- **THEN** le runtime l'enregistre avec ses références/hashes et retourne à l'orchestrateur un résultat d'étape normalisé contenant la sortie ou la référence produite

#### Scenario: Résultat `NEEDS_CLARIFICATION` ou `REFUSED`
- **WHEN** l'agent retourne `NEEDS_CLARIFICATION` ou `REFUSED` avec questions ou motif
- **THEN** le runtime ne produit aucun artefact et retourne un résultat structuré à l'orchestrateur, qui escalade selon la politique MVP sans modifier l'état de manière non prévue

#### Scenario: Erreur transitoire ou permanente
- **WHEN** l'invocation échoue avec une erreur de fournisseur, de timeout, d'outil ou de schéma
- **THEN** le runtime retourne un résultat classé `TRANSIENT_ERROR` ou `PERMANENT_ERROR` avec un code normalisé, sans exposer d'exception propre au fournisseur ni de sortie partielle comme artefact valide

#### Scenario: Idempotence d'invocation
- **WHEN** la même invocation `(workflow_run_id, step_name, attempt)` est rejouée après reprise
- **THEN** le résultat déjà enregistré est réutilisé sans nouvel appel externe ni second effet de bord

### Requirement: Mode d'exécution déterministe simulé pour le MVP et la CI
Le runtime d'agents SHALL supporter un mode d'exécution simulé/déterministe sans LLM réel ni outil externe, utilisable par MVP-1 et la CI, tout en conservant les mêmes contrats d'entrée, de sortie, de validation, de politique d'outils et de traçabilité que les agents réels.

#### Scenario: Agent simulé en MVP-1
- **WHEN** le pipeline est exécuté en mode simulé avec un fournisseur de résultats déterministe
- **THEN** chaque étape du pipeline peut recevoir un résultat structuré scripté et l'orchestrateur applique les mêmes règles de transition, d'idempotence et de reprise qu'avec un agent réel

#### Scenario: Aucun appel externe en mode CI fake
- **WHEN** le mode fake/simulé est activé en CI
- **THEN** aucun appel LLM, GitHub ou sandbox réelle n'est effectué et aucun secret réel n'est requis

#### Scenario: Traçabilité identique en mode simulé
- **WHEN** un agent simulé est invoqué
- **THEN** l'invocation est enregistrée avec ses identifiants, statut, hashes et traces comme une invocation réelle, en indiquant le mode simulé
