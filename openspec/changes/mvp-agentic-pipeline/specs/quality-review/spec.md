# Spec Delta — Quality Review, Sandbox et agents Coding/Testing (MVP-4)

## ADDED Requirements

### Requirement: SandboxPort et politique de commandes structurées

Toute exécution de code/test SHALL passer par `SandboxPort` avec une commande définie par une politique versionnée structurée (`program`, `args`, répertoire, timeout, rôles, marqueurs, environnement non secret), jamais par une chaîne shell issue du LLM.

#### Scenario: Commande autorisée
- **WHEN** le Testing ou Coding Agent demande un `command_id` autorisé pour son rôle
- **THEN** l'hôte résout la définition de commande dans la politique et l'exécute sans shell ni interpolation arbitraire.

#### Scenario: Commande non autorisée ou secret
- **WHEN** un `command_id` est inconnu, hors rôle, ou qu'une variable d'environnement ressemble à un secret
- **THEN** la demande est refusée avant toute exécution.

### Requirement: Adaptateur Docker durci et double déterministe CI

L'adaptateur Docker SHALL exécuter chaque commande dans un conteneur éphémère non-root, rootfs read-only, capacités supprimées, `no-new-privileges`, réseau désactivé par défaut, limites CPU/mémoire/PID/tmpfs et bind unique du workspace en lecture seule ; un double déterministe scripté MUST permettre les tests CI sans Docker.

#### Scenario: Conteneur durci
- **WHEN** une commande est exécutée via l'adaptateur Docker
- **THEN** le conteneur utilise l'image configurée, les drapeaux de durcissement requis, aucun socket Docker, aucun secret hôte, et est supprimé après usage ou timeout.

#### Scenario: Mode CI sans infrastructure externe
- **WHEN** le mode déterministe est configuré
- **THEN** seuls des résultats scriptés explicitement sont retournés, sans processus hôte ni Docker ; ce mode est distinct de la sandbox réelle.

### Requirement: Classification PASS/FAIL/BLOCKED/ERROR et preuves liées au commit

Le service Quality Review SHALL lier chaque exécution au commit exact du workspace propre, persister l'exécution et une preuve hashée immuable, et distinguer PASS, FAIL, BLOCKED et ERROR ; un code de sortie nul sans marqueur de succès MUST être BLOCKED.

#### Scenario: Succès/échec de tests
- **WHEN** une commande autorisée se termine avec succès et marqueur requis ou échoue avec code non nul
- **THEN** le résultat est respectivement `PASS` ou `FAIL`, avec compteurs éventuels, durée, preuve et hash enregistrés et rejouables par clé d'idempotence.

#### Scenario: Preuve insuffisante ou environnement
- **WHEN** le code de sortie est nul sans marqueur de succès, le timeout/limite survient, une erreur d'environnement est détectée ou le workspace est non propre
- **THEN** le résultat est `BLOCKED` ; une erreur sandbox est `ERROR` ; aucune preuve n'est déclarée `PASS` à tort.

#### Scenario: Références M2
- **WHEN** les preuves sont produites
- **THEN** le workflow enregistre les références externes M2 existantes `TEST` et `EVIDENCE` pointant le commit et les hashes, sans modifier les contrats M2.

### Requirement: Coding Agent réel et outils bornés

Le Coding Agent SHALL analyser les artefacts amont et le workspace via une boucle d'outils bornée et typée (`list_files`, `read_file`, `search_text`, `write_file`, `create_file`, `commit`, `run_command`, `finish`), écrire uniquement dans le workspace actif et retourner une référence `CODE_CHANGE` après commit.

#### Scenario: Boucle bornée et commit
- **WHEN** le Coding Agent travaille sur les tâches
- **THEN** chaque action passe par `CodingToolbox`, la boucle est limitée par un maximum configurable, un commit est requis avant `finish`, et la référence `CODE_CHANGE` contient branche, SHA et hash de changement.

#### Scenario: Refus et épuisement
- **WHEN** une action est refusée ou que la boucle atteint sa limite sans commit
- **THEN** le refus est retourné comme observation non fiable ou l'échec est normalisé (`CODING_LOOP_EXHAUSTED`/`CODE_CHANGE_MISSING`) sans boucle infinie.

### Requirement: Testing Agent réel et boucle Coding/Testing

Le Testing Agent SHALL choisir uniquement des commandes autorisées, les exécuter en lecture seule, analyser les résultats réels avec le LLM et produire références `TEST`/`EVIDENCE` et statut ; la boucle `TESTING → IMPLEMENTING` réutilise la limite de correction M3.1/MVP-1 et escalade à l'épuisement.

#### Scenario: Échec corrigible
- **WHEN** le Testing Agent obtient `FAIL` sous la limite de corrections
- **THEN** le workflow revient à `IMPLEMENTING` avec feedback et preuves conservées, le Coding Agent corrige et commit, puis les tests sont relancés.

#### Scenario: Épuisement des corrections
- **WHEN** le nombre maximal configuré de corrections est atteint
- **THEN** le workflow passe `ESCALATED` avec `ITERATIONS_EXHAUSTED` en conservant preuves, feedback et commits, sans se déclarer terminé.

#### Scenario: Statut non corrigible ou environnement
- **WHEN** le résultat est `BLOCKED` ou `ERROR`
- **THEN** il n'est pas attribué à tort au code : `BLOCKED` escalade et `ERROR` est propagé comme erreur transitoire normalisée.

### Requirement: Intégration pipeline, sécurité, observabilité et limites

Le runtime hybride SHALL exécuter Product/Specification/Architecture/Planning/Coding/Testing réels et Review/PR simulés, séquentiellement, en préservant portes humaines persistées et isolation ; observabilité OTel `coding.task`, `sandbox.execute`, `testing.run`, `testing.result`, `tool.call`.

#### Scenario: Pipeline déterministe CI
- **WHEN** le pipeline s'exécute en mode CI déterministe avec dépôt synthétique local et sandbox scriptée
- **THEN** workspace, commits, tests, correction éventuelle, portes humaines et complétion fonctionnent sans LLM réel ni infrastructure externe.

#### Scenario: Aucune fuite ni automatisation dangereuse
- **WHEN** des contenus de dépôt ou sorties de commandes sont traités
- **THEN** ils restent non fiables, aucune commande shell arbitraire/accès hôte/secret n'est permis, aucune Pull Request n'est créée ou fusionnée et aucune purge automatique n'est activée.
