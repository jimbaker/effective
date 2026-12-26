"""A fixed layout for the tests that draw a graph."""

from effective.graph.layout import Geometry, NodeGeometry, Rect


def column(graph) -> Geometry:
    """`graph`'s nodes in a column."""
    nodes = tuple(
        NodeGeometry(node.id, Rect(0.0, 90.0 * at, node.size.width, node.size.height))
        for at, node in enumerate(graph.nodes)
    )
    return Geometry(graph.id, Rect(0.0, 0.0, 400.0, 90.0 * len(nodes)), nodes)
