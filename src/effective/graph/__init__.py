"""Graphs of a run, projected from its recorded op keys.

| module                        | what it holds                                                 |
|-------------------------------|---------------------------------------------------------------|
| `effective.graph.view`        | the run graph from op keys: folds, projections, Mermaid, text |
| `effective.graph.connections` | what a drawing's lines show, as data                          |
| `effective.graph.lineage`     | op-key sequences: canonicalize, align and diff them           |
| `effective.graph.layout`      | the layout seam: a run graph in, geometry and SVG out         |

The package body is this table; a caller imports the module it names, so importing
`effective.graph` loads only that module."""
