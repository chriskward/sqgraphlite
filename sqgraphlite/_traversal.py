from __future__ import annotations


class _TraversalMixin:
    def neighbors(
        self,
        node_id: str,
        node_type: str,
        edge_type: str | None = None,
        direction: str = "out",
    ) -> list[dict]:
        """
        Return neighboring nodes connected to the given node.

        *direction* is one of ``'out'`` (default), ``'in'``, or ``'both'``.
        Optionally restrict traversal to a single *edge_type*.
        """
        ph = self.backend.placeholder
        edge_types = (
            [self._get_edge_type(edge_type)]
            if edge_type
            else [self._get_edge_type(et.name) for et in self.schema.edge_types]
        )

        results: list[dict] = []
        seen: set[tuple[str, str]] = set()

        for et in edge_types:
            table = f"edge_{et.name.lower()}"

            if direction in ("out", "both"):
                rows = self.backend.execute(
                    f"SELECT to_node_id, to_node_type FROM {table} WHERE from_node_id = {ph}",
                    (node_id,),
                )
                for row in rows:
                    key = (row["to_node_id"], row["to_node_type"].lower())
                    if key not in seen:
                        seen.add(key)
                        neighbor = self.get_node(row["to_node_type"], row["to_node_id"])
                        if neighbor:
                            results.append(neighbor)

            if direction in ("in", "both"):
                rows = self.backend.execute(
                    f"SELECT from_node_id, from_node_type FROM {table} WHERE to_node_id = {ph}",
                    (node_id,),
                )
                for row in rows:
                    key = (row["from_node_id"], row["from_node_type"].lower())
                    if key not in seen:
                        seen.add(key)
                        neighbor = self.get_node(row["from_node_type"], row["from_node_id"])
                        if neighbor:
                            results.append(neighbor)

        return results

    def shortest_path(
        self,
        from_id: str,
        from_type: str,
        to_id: str,
        to_type: str,
        edge_type: str | None = None,
        max_depth: int = 20,
    ) -> list[dict] | None:
        """
        BFS shortest path between two nodes.

        Returns the list of node dicts along the path (inclusive of endpoints),
        or *None* if no path exists within *max_depth* hops.
        """
        if from_id == to_id and from_type.lower() == to_type.lower():
            node = self.get_node(from_type, from_id)
            return [node] if node else None

        visited: set[tuple[str, str]] = {(from_id, from_type.lower())}
        queue: list[list[tuple[str, str]]] = [[(from_id, from_type)]]

        while queue:
            path = queue.pop(0)
            if len(path) >= max_depth:
                continue
            cur_id, cur_type = path[-1]

            for neighbor in self.neighbors(cur_id, cur_type, edge_type=edge_type, direction="out"):
                nid = neighbor["id"]
                ntype = neighbor["_type"]
                key = (nid, ntype.lower())
                if key in visited:
                    continue
                new_path = path + [(nid, ntype)]
                if nid == to_id and ntype.lower() == to_type.lower():
                    return [self.get_node(t, i) for i, t in new_path]
                visited.add(key)
                queue.append(new_path)

        return None
