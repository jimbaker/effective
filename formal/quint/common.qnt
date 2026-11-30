// Pure list and set functions more than one model uses, imported with
// `import common.* from "./common"`. Each model names the predicate over its own state and keeps
// its actions, fairness assumptions, and temporal properties together.

module common {
  // The indices of the lists in `ls` that still hold something: a gather's branches with work
  // left.
  pure def nonEmptyIndices(ls: List[List[a]]): Set[int] =
    ls.indices().filter(i => ls[i].length() > 0)

  // The n lowest members of s.
  pure def lowest(s: Set[int], n: int): Set[int] = s.filter(i => s.filter(j => j < i).size() < n)
}
