# Spec Delta — GitHub sortant contrôlé, Review/PR réels et approbation liée (MVP-5)

## ADDED Requirements

### Requirement: Review Agent lecture seule lié au commit testé
L'agent Review réel SHALL utiliser le prompt versionné `review@v1`, produire un rapport structuré persistant (`quality_review.review_reports`) et ne disposer d'aucun outil d'écriture, de commit, de shell, de push, GitHub ou credential ; il MUST refuser `APPROVED` si le SHA revu diffère du commit courant ou si aucune preuve `TEST` `PASS` n'existe sur ce commit exact.

#### Scenario: Revue approuvée
- **WHEN** l'agent Review reçoit un diff borné et des preuves de tests `PASS` liées au SHA courant et retourne un rapport `APPROVED` sans finding
- **THEN** le rapport est persisté de façon idempotente avec statut, SHA revu, références de preuve et provenance, et l'étape prépare la proposition PR

#### Scenario: Revue non conforme
- **WHEN** l'agent Review retourne `CHANGES_REQUESTED` avec au moins un finding bloquant, ou si le SHA revu/preuve est incohérent
- **THEN** aucun `APPROVED` n'est accepté ; `CHANGES_REQUESTED` revient à `IMPLEMENTING` avec feedback dans la limite d'itérations, les incohérences bloquent l'approbation

#### Scenario: Injection ou secret dans le contexte
- **WHEN** un contenu externe contient des instructions hostiles ou des motifs de secrets
- **THEN** le contenu reste une donnée inerte dans `<untrusted_context>`, les secrets sont expurgés et aucune règle de l'agent n'est modifiée

### Requirement: Proposition PR fidèle et sans accès GitHub
L'agent PR réel SHALL utiliser `pull_request@v1` et préparer titre, corps, branches, SHA, résumé, références d'artefacts/tâches/tests/preuves et décisions d'architecture uniquement depuis les artefacts persistés et preuves du contexte ; il MUST refuser toute référence fabriquée, tout SHA/branche incohérent ou contenu secret et MUST ne jamais appeler GitHub.

#### Scenario: Proposition préparée
- **WHEN** une revue est approuvée sur un commit avec artefacts SDD complets et preuves
- **THEN** l'agent PR produit une proposition structurée liée à ce commit, avec des références toutes présentes dans le contexte, sans réseau ni outil d'écriture

#### Scenario: Référence inventée
- **WHEN** la sortie LLM cite un artefact, une tâche, un test ou une preuve absent du contexte
- **THEN** la proposition est rejetée avant toute persistance ou approbation

### Requirement: Approbation humaine liée à la proposition exacte
Une demande d'approbation PR SHALL persister une proposition immuable et son hash canonique couvrant dépôt, installation, branche source, branche de base, SHA, titre, corps et références ; seule une décision humaine autorisée `APPROVED` liée à ce hash MUST permettre la livraison ; l'auto-approbation MUST être refusée ; toute modification de la proposition ou du workspace après approbation MUST invalider l'approbation et exiger une nouvelle approbation.

#### Scenario: Approbation valide
- **WHEN** un opérateur humain autorisé approuve la demande dont la proposition correspond exactement au dernier rapport de revue et au workspace courant
- **THEN** l'approbation est enregistrée avec le hash, l'audit et les champs de proposition persistés

#### Scenario: Proposition ou workspace modifié
- **WHEN** le hash de proposition ou le SHA/branches/état propre du workspace diffère de l'approbation
- **THEN** aucune branche n'est poussée et aucune PR n'est créée ; le workflow revient en correction (`IMPLEMENTING`) pour nouvelle revue/approbation

#### Scenario: Rejet ou auto-approbation
- **WHEN** l'opérateur rejette ou quand le demandeur/agent tente d'approuver sa propre demande PR
- **THEN** le rejet poursuit la boucle de correction existante et l'auto-approbation est refusée sans effet de bord

### Requirement: Création GitHub idempotente en moindre privilège, sans fusion
L'intégration GitHub sortante SHALL utiliser une GitHub App limitée à `metadata: read`, `contents: write` et `pull_requests: write`, avec jeton d'installation éphémère en cache mémoire et aucun secret persisté ; elle MUST pousser uniquement une branche `specflow/<run-id>` non protégée sans force, rechercher une PR existante avant création et persister la PR réelle de façon unique ; aucune opération de fusion, fermeture ou approbation de PR MUST exister.

#### Scenario: Push contrôlé
- **WHEN** la branche distante est absente et le SHA correspond au commit approuvé
- **THEN** la branche est poussée sans force avec credential éphémère puis le SHA distant est revérifié

#### Scenario: Divergence ou branche protégée
- **WHEN** la branche distante existe avec un autre SHA ou la cible est protégée/hors allowlist
- **THEN** le push est refusé sans force et aucune PR n'est créée

#### Scenario: Réponse ambiguë ou rejeu
- **WHEN** la création de PR est rejouée après timeout, erreur 5xx ou crash après création distante
- **THEN** la PR distante existante est retrouvée/adoptée et persistée (`pull_requests`, unique par clé d'idempotence/clé naturelle) sans doublon ; le workflow n'atteint `COMPLETED` qu'après persistance de la PR réelle

#### Scenario: Fusion
- **WHEN** un composant ou agent tente une fusion ou une opération associée
- **THEN** aucune méthode ni route de fusion n'existe ; la fusion reste exclusivement une décision humaine sur GitHub
