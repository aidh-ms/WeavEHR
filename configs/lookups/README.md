# Shared terminology lookups

Each CSV contains exact `source,target` string pairs for the YAML `lookup` callback. Read both columns as strings to preserve leading zeros. The ICD tables come from the [pinned reprodICU dictionaries](https://github.com/CUB-CORR/reprodICU/tree/1dfb0c2bf5ce020ecb3d9f863ff82530c583e974/src/reprodICU/mappings/_icd_codes).

| Target | Source in reprodICU | Pairs |
| --- | --- | ---: |
| ICD-9 → ICD-10 diagnoses | `icd9_diagnoses.csv` | 10,815 |
| ICD-10 → ICD-9 diagnoses | `icd10_diagnoses.csv` | 8,888 |
| ICD-9 → ICD-10 procedures | `icd9_procedures.csv` | 355 |
| ICD-10 → ICD-9 procedures | `icd10_procedures.csv` | 31,294 |

Each direction uses its own source file. Group the nonempty source rows by source code and retain the row only when all listed targets resolve to one identifiable code. The dictionary exports ICD-9 procedure codes as numbers, which strips leading zeros. Only entries with four surviving digits can be interpreted without reconstructing a lost digit. In the reverse file, remove the trailing numeric serialization suffix `.0` before checking the four digits. The original diagnosis or procedure remains available on the WeavEHR event, including when the crosswalk has no usable target. The secondary code records a terminology correspondence. Clinical equivalence depends on the use case.

The chapter and subchapter tables expand the pipe-separated prefixes in `icd_chapters.csv` and `icd_subchapters.csv`. Each prefix must have one title. The mapping checks the longest prefix first. The APACHE table applies the same uniqueness rule to exact, unpunctuated diagnosis codes in `icd_diagnoses_apache.csv`.
