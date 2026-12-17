# ADR-0007 — Exécution de code et de tests en bac à sable isolé

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

SpecFlow exécute du code et des tests issus du dépôt cible ou générés par des agents LLM, sur la base d'entrées potentiellement hostiles (dépendances, scripts, contenus malveillants). Exécuter ces commandes sur l'hôte du worker ou dans le conteneur applicatif exposerait les secrets, la base de données, le réseau interne et les autres workflows.

## Décision

Toute exécution de code, de commande ou de test déclenchée dans le cadre d'un workflow s'effectue dans un **bac à sable éphémère et isolé** :

- Conteneur non privilégié (non-root, sans capabilities élevées, sans socket hôte), système de fichiers de base en lecture seule, répertoire de travail dédié.
- Limites de ressources (CPU, mémoire, PIDs, disque, durée maximale) et sortie tuée au dépassement.
- Réseau sortant interdit par défaut ; destinations autorisées uniquement par politique ; accès aux métadonnées cloud bloqué.
- Aucun secret d'infrastructure dans le bac à sable ; identifiants éphémères dédiés si absolument nécessaires, jamais exposés au modèle ni journalisés.
- Un bac à sable par exécution, détruit après usage ; images épinglées par digest depuis un registre approuvé.
- Isolation renforcée (gVisor ou microVM) visée avant mise en production de l'exécution de code ; le choix précis est une question ouverte (OQ-01).
- Le runtime expose un port `SandboxRunner` ; l'adaptateur concret est remplaçable.

## Alternatives considérées

1. **Exécution dans le conteneur worker** : simple, mais accès aux secrets applicatifs, à la base et au réseau ; inacceptable.
2. **Exécution sur l'hôte / runners partagés** : risque maximal d'évasion et de persistance ; écarté.
3. **Déléguer toute exécution à GitHub Actions** : isolation fournie et intégration naturelle, mais couplage fort au dépôt, latence, contrôle limité des politiques et des preuves, difficulté d'exécution avant PR ; envisageable comme complément, pas comme unique mécanisme.
4. **Conteneurs standards sans durcissement** : suffisant pour un prototype, mais évasion possible via noyau partagé ; insuffisant comme cible de production.

## Conséquences

**Positives**
- Limitation de l'impact d'un code malveillant ou d'une injection ; protégeons secrets, base et infrastructure.
- Preuves de tests fiables issues d'un environnement tracé.
- Portabilité de l'adaptateur de sandbox.

**Négatives / risques**
- Coût et latence de création d'environnements éphémères.
- Complexité opérationnelle (pool d'exécuteurs, nettoyage, images, limites).
- L'isolation n'est jamais absolue : vulnérabilités du runtime d'isolation à suivre ; besoin de mises à jour et de tests de sécurité.
- Les tests nécessitant des services externes exigent des identifiants/mocks contrôlés.

## Références

- [`docs/security/threat-model.md`](../security/threat-model.md)
- [`docs/architecture/open-questions.md`](../architecture/open-questions.md) (OQ-01)
