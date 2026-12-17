# ADR-0015 — Format canonique JSON et stockage de contenus adressé par hash

- **Statut** : Accepté (M2)
- **Date** : 2026-12-17

## Contexte

Le Production SDD Engine doit produire des artefacts vérifiables, immuables et indépendants d'OpenSpec, des fournisseurs LLM et des outils. Les approbations, validations et liens de traçabilité doivent référencer une version exacte par une empreinte fiable. Il faut choisir un format canonique, des schémas versionnés et un mode de stockage cohérent avec ADR-0005 (métadonnées PostgreSQL, contenus en magasin d'objets adressé par hash).

## Décision

- **Format canonique de persistance et de hash** : `SPEC-CANON-JSON v1`, sous-ensemble strict et documenté de JSON canonique — UTF-8 sans BOM, chaînes NFC, clés triées, aucun doublon de clé, séparateurs/échappements minimaux, nombres limités aux entiers signés (pas de flottants, NaN, Infinity), profondeur et tailles bornées.
- **Markdown restreint** uniquement dans les champs texte (présentation) : pas de HTML brut ni de script ; Markdown n'est jamais le format canonique.
- **Schémas** : JSON Schema 2020-12 versionné par `(artifactType, schemaVersion)`, immuable ; contrats Pydantic v2 aux frontières avec tests de parité.
- **Empreinte** : `contentHash = "sha256:<hex>"` sur un préfixe de séparation de domaine `specflow:sdd:v1:<artifactType>:<schemaVersion>\n` suivi des octets canoniques ; `ArtifactRef` inclut `schemaVersion`, `version`, `contentHash`.
- **Stockage** : métadonnées et graphe dans PostgreSQL (`specification`), contenus et pièces jointes dans un magasin adressé par hash derrière `ContentStorePort` (`sha256/<hex>`). Écriture idempotente avant transaction, vérification du hash à la lecture, GC des orphelins.

## Alternatives considérées

1. **JSON libre (sans canonicalisation)** : simple mais hashes non reproductibles (ordre des clés, espaces, Unicode, nombres) ; rejeté.
2. **YAML canonique** : lisible, mais ambiguïtés de typage, commentaires, ancres, canonicalisation fragile ; rejeté.
3. **Markdown structuré comme format canonique** : lisible mais parsing fragile et sémantique non vérifiable ; conservé uniquement comme rendu/champs texte.
4. **Stockage des contenus en JSONB PostgreSQL** : transactionnel et requêtable, mais contredit la séparation contenu/objet d'ADR-0005 et alourdit la base ; écarté pour M2.
5. **Pydantic comme unique source de schéma** : pratique en Python mais lie les clients ; JSON Schema est portable, Pydantic reste le contrat d'entrée/sortie.

## Conséquences

**Positives**
- Hashes reproductibles et vérifiables, indépendants du langage et des outils.
- Détection d'altération, déduplication naturelle des contenus identiques.
- Compatibilité avec ADR-0005 et indépendance vis-à-vis d'OpenSpec.

**Négatives / risques**
- Le canonicaliseur et la validation doivent être rigoureusement spécifiés et testés par propriétés.
- Les évolutions de schémas nécessitent une politique de compatibilité/dépréciation (OQ-17).
- Le stockage objet ajoute la gestion des orphelins et un contrôle d'intégrité à la lecture.

## Références

- [`docs/specifications/sdd-artifacts.md`](../specifications/sdd-artifacts.md)
- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`ADR-0005`](0005-artefacts-sdd-immuables.md)
