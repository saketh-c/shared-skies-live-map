"""County lines and the state's outer edge, as chains of the tracts' own arcs.

They are made of the same arcs as the tracts, so at every zoom they lie exactly
on tract borders.
"""


def border_lines(topo, county):
    """[(1 for the state's outer edge or 0 for a county line, chain of arcs)].

    `county` gives each tract's county. All arcs between the same two counties
    are strung together, and so is the outer edge, because one long line has
    smoother corners than many short ones.
    """
    borders = {}
    for i, owners in enumerate(topo.arc_owners):
        sides = tuple(sorted({county[t] for t in owners}))
        if len(owners) == 1:
            borders.setdefault((), []).append(i)      # nothing on the other side
        elif len(sides) == 2:
            borders.setdefault(sides, []).append(i)
    return [(int(sides == ()), chain)
            for sides, members in sorted(borders.items())
            for chain in string_together(topo.arcs, members)]


def string_together(arcs, members):
    """Joins one border's arcs end to end into as few chains as possible."""
    at = {}                                           # node: the arcs that end there
    for i in members:
        for end in (int(arcs[i][0]), int(arcs[i][-1])):
            at.setdefault(end, []).append(i)
    used = set()

    def walk(node, i):
        chain = []
        while i is not None:
            used.add(i)
            forward = bool(arcs[i][0] == node)
            chain.append((i, forward))
            node = int(arcs[i][-1 if forward else 0])
            # Go on only where exactly two arcs meet; elsewhere the border ends or forks.
            onward = [j for j in at[node] if j not in used] if len(at[node]) == 2 else []
            i = onward[0] if onward else None
        return chain

    chains = [walk(node, i) for node in sorted(at) if len(at[node]) != 2
              for i in at[node] if i not in used]
    # What is left has no ends: closed loops.
    return chains + [walk(int(arcs[i][0]), i) for i in members if i not in used]
