import Mathlib.Logic.Function.Basic
import Mathlib.Data.List.Nodup
import Effective.Scopes

/-!
# Effective: the walk gives every op it places a key of its own

A durable run stores each op's checkpoint under a key, and a replay finds the checkpoint again by
recomputing the key. Two ops placed under one key would share a checkpoint: the second would
replay the first's result. This file models how the code numbers a run's ops and proves that it
gives each op a distinct key.

The code's rule is `FramePosition` in `effective.keys.frame`, which every walk (recording, replay,
the durable handler, the fork drivers) holds one of per **thread of control**:

* a step's key is its own identity under the thread's frames, at its **occurrence**: the count of
  earlier placements of the same full key in the thread (`FramePosition.place`), stored as `#N`
  past the first;
* a sleep's identity is `sleep:{n}`, `n` the thread's sleep ordinal (`next_sleep`), then placed as
  a step is;
* a gather takes the thread's next gather ordinal `g` (`next_gather`), and its branch `i` runs as a
  fresh thread under the frame `gather:{g},{i};`;
* a race takes the thread's next race ordinal `r` (`next_race`), its branch `i` runs as a fresh
  thread under `race:{r},{i};`, and the race itself records its choice and its endings under
  `race:{r};` (`race_choice`, `race_endings`);
* a scope runs its body in the same thread under one more frame, its atom, so the body shares the
  thread's ordinals and placement counts (`RecordingHandler._scope`).

`walk` is that rule over a workflow tree, and `walk_nodup` the theorem: the keys one walk places
are pairwise distinct, for every tree. The key here is structured (frames, identity, occurrence);
`Scopes.lean` proves the stored string determines the frames' atoms and the identity, and the rest
of the way to distinct strings rests on the code's refusals (`formal/correspondence/name-encoding.md`'s
Assumptions). `KeyVectors.lean` holds this walk to the code's: `tests/test_key_walk_conformance.py`
records, replays, and durably runs each fixture tree and requires the code's keys to be ones this
walk places.

A step here is placed unnumbered: the code places a key that already carries an occurrence as
written, and refuses an author's numbered step name, await name, and ledger id.

Two counterexamples show why the numbering is needed, each a collision checked by `decide`: a gather frame that
drops the gather's ordinal (the collision between two gathers' calls), and a step placed with
no occurrence.
-/

namespace Effective.Keys

/-- A frame on a key's path: an author's scope atom, a gather branch `gather:{g},{i}`, a race
    branch `race:{r},{i}`, or the race's own record frame `race:{r}`. -/
inductive Fr where
  | scope (a : String)
  | gather (g i : Nat)
  | race (r i : Nat)
  | raceRec (r : Nat)
deriving DecidableEq, Repr

/-- A placed key: the frames outermost first, the op's own identity (`step;tool:a`, `sleep:3`,
    `choice`), and its occurrence in the thread, `1` for the bare key and `N` for `#N`. -/
structure Key where
  frames : List Fr
  ident : String
  occ : Nat
deriving DecidableEq, Repr

/-- A workflow tree: what a walk meets, in order. A step stands for every op the walk places by
    its own identity (a step, an await, a ledger append, an artifact). -/
inductive Op where
  | step (ident : String)
  | sleep
  | gather (branches : List (List Op))
  | race (branches : List (List Op))
  | scoped (atom : String) (body : List Op)

/-- One thread of control's ordinals, `FramePosition`: the next gather, race and sleep ordinals,
    and how many times each full key (frames and identity) has been placed. -/
structure Pos where
  gather : Nat
  race : Nat
  sleep : Nat
  placed : List Fr × String → Nat

/-- A fresh thread: every ordinal at zero and nothing placed. A gather's or a race's branch starts
    one. -/
def Pos.fresh : Pos := ⟨0, 0, 0, fun _ => 0⟩

/-- `FramePosition.place`: the key at its next occurrence, and the count raised. -/
def Pos.place (σ : Pos) (fs : List Fr) (n : String) : Pos × Key :=
  let c := σ.placed (fs, n) + 1
  ({ σ with placed := Function.update σ.placed (fs, n) c }, ⟨fs, n, c⟩)

mutual
/-- The keys a thread places walking `ops` under `path` from `σ`, and the thread's ordinals
    after. -/
def walk (path : List Fr) : Pos → List Op → Pos × List Key
  | σ, [] => (σ, [])
  | σ, o :: os =>
      let a := walkOp path σ o
      let b := walk path a.1 os
      (b.1, a.2 ++ b.2)

/-- The keys one op places. -/
def walkOp (path : List Fr) : Pos → Op → Pos × List Key
  | σ, .step n =>
      let p := σ.place path n
      (p.1, [p.2])
  | σ, .sleep =>
      let p := ({ σ with sleep := σ.sleep + 1 } : Pos).place path ("sleep:" ++ toString σ.sleep)
      (p.1, [p.2])
  | σ, .gather bs =>
      ({ σ with gather := σ.gather + 1 }, branches path (.gather σ.gather) 0 bs)
  | σ, .race bs =>
      ({ σ with race := σ.race + 1 },
        ⟨path ++ [.raceRec σ.race], "choice", 1⟩ :: branches path (.race σ.race) 0 bs
          ++ [⟨path ++ [.raceRec σ.race], "endings", 1⟩])
  | σ, .scoped a body => walk (path ++ [.scope a]) σ body

/-- The keys of branches `i, i+1, …`, each a fresh thread under the frame `frame i`. -/
def branches (path : List Fr) (frame : Nat → Fr) : Nat → List (List Op) → List Key
  | _, [] => []
  | i, b :: bs => (walk (path ++ [frame i]) Pos.fresh b).2 ++ branches path frame (i + 1) bs
end

/-! ## The stored string -/

/-- A frame's atom: `gather_prefix`, `race_prefix` and the race record's frame in
    `effective.keys.processor`, or the author's scope atom. -/
def Fr.atom : Fr → String
  | .scope a => a
  | .gather g i => s!"gather:{g},{i}"
  | .race r i => s!"race:{r},{i}"
  | .raceRec r => s!"race:{r}"

/-- The string a key is stored under: `Scopes.flatten` over the frames' atoms and the identity,
    then `#N` past the first occurrence (`Key.occurrence`). -/
def Key.stored (k : Key) : String :=
  String.ofList (Scopes.flatten (k.frames.map (·.atom.toList)) k.ident.toList)
    ++ if k.occ ≤ 1 then "" else s!"#{k.occ}"

/-! ## Counterexamples -/

/-- Two gathers of one branch each, the same step in both. -/
def twoGathers : List Op := [.gather [[.step "step;tool:a"]], .gather [[.step "step;tool:a"]]]

/-- A gather frame with its ordinal dropped: `gather:{i}` for `gather:{g},{i}`. -/
def dropOrdinal : Fr → Fr
  | .gather _ i => .gather 0 i
  | f => f

/-- **The gather ordinal's regression, by `decide`.** Without the ordinal the two gathers' steps
    are placed under one key. -/
example :
    (walk [] Pos.fresh twoGathers).2.map (fun k => { k with frames := k.frames.map dropOrdinal })
      = [⟨[.gather 0 0], "step;tool:a", 1⟩, ⟨[.gather 0 0], "step;tool:a", 1⟩] := by decide

/-- The walk on the same tree: the second gather is `gather:1,0`. -/
example :
    (walk [] Pos.fresh twoGathers).2
      = [⟨[.gather 0 0], "step;tool:a", 1⟩, ⟨[.gather 1 0], "step;tool:a", 1⟩] := by decide

/-- **The occurrence's regression, by `decide`.** One step twice in a thread: with the occurrence
    dropped, the two placements share a key; the walk places the second at `#2`. -/
example :
    (walk [] Pos.fresh [.step "step;tool:a", .step "step;tool:a"]).2.map (·.occ) = [1, 2]
      ∧ (walk [] Pos.fresh [.step "step;tool:a", .step "step;tool:a"]).2.map
          (fun k => (k.frames, k.ident)) = [([], "step;tool:a"), ([], "step;tool:a")] := by decide

/-! ## The proof -/

/-- The first frame past a thread's scopes: `none` for a key the thread placed itself, and the
    branch or record frame for a key placed under one of the thread's gathers or races. -/
def lead : List Fr → Option Fr
  | [] => none
  | .scope _ :: m => lead m
  | f :: _ => some f

/-- The ordinals only grow. -/
structure Grows (σ σ' : Pos) : Prop where
  gather : σ.gather ≤ σ'.gather
  race : σ.race ≤ σ'.race
  placed : ∀ x, σ.placed x ≤ σ'.placed x

theorem Grows.refl (σ : Pos) : Grows σ σ := ⟨Nat.le_refl _, Nat.le_refl _, fun _ => Nat.le_refl _⟩

theorem Grows.trans {σ₁ σ₂ σ₃ : Pos} (a : Grows σ₁ σ₂) (b : Grows σ₂ σ₃) : Grows σ₁ σ₃ :=
  ⟨Nat.le_trans a.gather b.gather, Nat.le_trans a.race b.race,
    fun x => Nat.le_trans (a.placed x) (b.placed x)⟩

/-- Where a key a thread placed between `σ` and `σ'` sits in the thread's numbering: placed by the
    thread itself at an occurrence counted in that span, or under a gather or race whose ordinal
    was handed out in it. -/
def Span (σ σ' : Pos) (k : Key) : Option Fr → Prop
  | none => σ.placed (k.frames, k.ident) < k.occ ∧ k.occ ≤ σ'.placed (k.frames, k.ident)
  | some (.gather g _) => σ.gather ≤ g ∧ g < σ'.gather
  | some (.race r _) => σ.race ≤ r ∧ r < σ'.race
  | some (.raceRec r) => σ.race ≤ r ∧ r < σ'.race
  | some (.scope _) => False

/-- Every key a walk from `σ` to `σ'` places lies under `path`, in the span. -/
def Placed (path : List Fr) (σ σ' : Pos) (ks : List Key) : Prop :=
  ∀ k ∈ ks, ∃ m, k.frames = path ++ m ∧ Span σ σ' k (lead m)

theorem Span.widen {σ₁ σ₂ σ₃ σ₄ : Pos} {k : Key} {l : Option Fr}
    (a : Grows σ₁ σ₂) (b : Grows σ₃ σ₄) (h : Span σ₂ σ₃ k l) : Span σ₁ σ₄ k l := by
  match l, h with
  | none, ⟨h₁, h₂⟩ => exact ⟨Nat.lt_of_le_of_lt (a.placed _) h₁, Nat.le_trans h₂ (b.placed _)⟩
  | some (.gather _ _), ⟨h₁, h₂⟩ => exact ⟨Nat.le_trans a.gather h₁, Nat.lt_of_lt_of_le h₂ b.gather⟩
  | some (.race _ _), ⟨h₁, h₂⟩ => exact ⟨Nat.le_trans a.race h₁, Nat.lt_of_lt_of_le h₂ b.race⟩
  | some (.raceRec _), ⟨h₁, h₂⟩ => exact ⟨Nat.le_trans a.race h₁, Nat.lt_of_lt_of_le h₂ b.race⟩

/-- Two spans that meet at `σ₂` share no key. -/
theorem Span.disjoint {σ₁ σ₂ σ₃ : Pos} {k : Key} {l : Option Fr}
    (a : Span σ₁ σ₂ k l) (b : Span σ₂ σ₃ k l) : False := by
  match l, a, b with
  | none, ⟨_, h₂⟩, ⟨h₃, _⟩ => exact absurd (Nat.lt_of_lt_of_le h₃ h₂) (Nat.lt_irrefl _)
  | some (.gather _ _), ⟨_, h₂⟩, ⟨h₃, _⟩ => exact absurd (Nat.lt_of_lt_of_le h₂ h₃) (Nat.lt_irrefl _)
  | some (.race _ _), ⟨_, h₂⟩, ⟨h₃, _⟩ => exact absurd (Nat.lt_of_lt_of_le h₂ h₃) (Nat.lt_irrefl _)
  | some (.raceRec _), ⟨_, h₂⟩, ⟨h₃, _⟩ => exact absurd (Nat.lt_of_lt_of_le h₂ h₃) (Nat.lt_irrefl _)

/-- A key under one of `branches`' frames: `frame j` for some `j ≥ i`. -/
def Under (path : List Fr) (frame : Nat → Fr) (i : Nat) (ks : List Key) : Prop :=
  ∀ k ∈ ks, ∃ j, i ≤ j ∧ ∃ m, k.frames = path ++ frame j :: m

/-- Placing a key counts it in its own span. -/
theorem place_ok (σ : Pos) (path : List Fr) (n : String) :
    Grows σ (σ.place path n).1 ∧ Placed path σ (σ.place path n).1 [(σ.place path n).2] := by
  refine ⟨⟨Nat.le_refl _, Nat.le_refl _, fun x => ?_⟩, ?_⟩
  · by_cases hx : x = (path, n)
    · subst hx; simp [Pos.place]
    · simp [Pos.place, Function.update_of_ne hx]
  · intro k hk
    simp only [List.mem_singleton] at hk
    subst hk
    exact ⟨[], by simp [Pos.place], by simp [Pos.place, Span, lead]⟩

mutual
theorem walk_ok (path : List Fr) : ∀ (σ : Pos) (ops : List Op),
    Grows σ (walk path σ ops).1 ∧ Placed path σ (walk path σ ops).1 (walk path σ ops).2
      ∧ (walk path σ ops).2.Nodup
  | σ, [] => ⟨Grows.refl σ, by simp [walk, Placed], by simp [walk]⟩
  | σ, o :: os => by
      obtain ⟨g₁, p₁, n₁⟩ := walkOp_ok path σ o
      obtain ⟨g₂, p₂, n₂⟩ := walk_ok path (walkOp path σ o).1 os
      simp only [walk]
      refine ⟨g₁.trans g₂, ?_, ?_⟩
      · intro k hk
        rcases List.mem_append.1 hk with hk | hk
        · obtain ⟨m, hm, hs⟩ := p₁ k hk
          exact ⟨m, hm, hs.widen (Grows.refl σ) g₂⟩
        · obtain ⟨m, hm, hs⟩ := p₂ k hk
          exact ⟨m, hm, hs.widen g₁ (Grows.refl _)⟩
      · refine List.nodup_append.2 ⟨n₁, n₂, fun k hk k' hk' he => ?_⟩
        subst he
        obtain ⟨m, hm, hs⟩ := p₁ k hk
        obtain ⟨m', hm', hs'⟩ := p₂ k hk'
        obtain rfl : m = m' := List.append_cancel_left (hm.symm.trans hm')
        exact hs.disjoint hs'

theorem walkOp_ok (path : List Fr) : ∀ (σ : Pos) (o : Op),
    Grows σ (walkOp path σ o).1 ∧ Placed path σ (walkOp path σ o).1 (walkOp path σ o).2
      ∧ (walkOp path σ o).2.Nodup
  | σ, .step n => by
      simp only [walkOp]
      obtain ⟨g, p⟩ := place_ok σ path n
      exact ⟨g, p, List.nodup_singleton _⟩
  | σ, .sleep => by
      simp only [walkOp]
      obtain ⟨g, p⟩ := place_ok { σ with sleep := σ.sleep + 1 } path ("sleep:" ++ toString σ.sleep)
      have g₀ : Grows σ { σ with sleep := σ.sleep + 1 } := ⟨Nat.le_refl _, Nat.le_refl _, fun _ => Nat.le_refl _⟩
      exact ⟨g₀.trans g, fun k hk => by
        obtain ⟨m, hm, hs⟩ := p k hk
        exact ⟨m, hm, hs.widen g₀ (Grows.refl _)⟩, List.nodup_singleton _⟩
  | σ, .gather bs => by
      simp only [walkOp]
      obtain ⟨u, nd⟩ := branches_ok path (.gather σ.gather) (fun _ _ h => by cases h; rfl) 0 bs
      refine ⟨⟨Nat.le_succ _, Nat.le_refl _, fun _ => Nat.le_refl _⟩, fun k hk => ?_, nd⟩
      obtain ⟨j, -, m, hm⟩ := u k hk
      exact ⟨.gather σ.gather j :: m, hm, by simp [Span, lead]⟩
  | σ, .race bs => by
      simp only [walkOp]
      obtain ⟨u, nd⟩ := branches_ok path (.race σ.race) (fun _ _ h => by cases h; rfl) 0 bs
      have notRec : ∀ k ∈ branches path (.race σ.race) 0 bs, k.frames ≠ path ++ [.raceRec σ.race] := by
        intro k hk he
        obtain ⟨j, -, m, hm⟩ := u k hk
        have := List.append_cancel_left (hm.symm.trans he)
        simp at this
      refine ⟨⟨Nat.le_refl _, Nat.le_succ _, fun _ => Nat.le_refl _⟩, fun k hk => ?_, ?_⟩
      · simp only [List.mem_append, List.mem_cons, List.mem_nil_iff, or_false] at hk
        rcases hk with (rfl | hk) | rfl
        · exact ⟨[.raceRec σ.race], rfl, by simp [Span, lead]⟩
        · obtain ⟨j, -, m, hm⟩ := u k hk
          exact ⟨.race σ.race j :: m, hm, by simp [Span, lead]⟩
        · exact ⟨[.raceRec σ.race], rfl, by simp [Span, lead]⟩
      · refine List.nodup_append.2 ⟨List.nodup_cons.2 ⟨fun hk => notRec _ hk rfl, nd⟩,
          List.nodup_singleton _, fun k hk k' hk' he => ?_⟩
        simp only [List.mem_singleton] at hk'
        subst hk'
        rcases List.mem_cons.1 hk with rfl | hk
        · simp at he
        · exact notRec k hk (by rw [he])
  | σ, .scoped a body => by
      simp only [walkOp]
      obtain ⟨g, p, nd⟩ := walk_ok (path ++ [.scope a]) σ body
      refine ⟨g, fun k hk => ?_, nd⟩
      obtain ⟨m, hm, hs⟩ := p k hk
      exact ⟨.scope a :: m, by simp [hm], hs⟩

theorem branches_ok (path : List Fr) (frame : Nat → Fr) (inj : Function.Injective frame) :
    ∀ (i : Nat) (bs : List (List Op)),
      Under path frame i (branches path frame i bs) ∧ (branches path frame i bs).Nodup
  | _, [] => ⟨by simp [branches, Under], by simp [branches]⟩
  | i, b :: bs => by
      obtain ⟨-, p, n₁⟩ := walk_ok (path ++ [frame i]) Pos.fresh b
      obtain ⟨u, n₂⟩ := branches_ok path frame inj (i + 1) bs
      have here : ∀ k ∈ (walk (path ++ [frame i]) Pos.fresh b).2, ∃ m, k.frames = path ++ frame i :: m :=
        fun k hk => by
          obtain ⟨m, hm, -⟩ := p k hk
          exact ⟨m, by simp [hm]⟩
      simp only [branches]
      refine ⟨fun k hk => ?_, List.nodup_append.2 ⟨n₁, n₂, fun k hk k' hk' he => ?_⟩⟩
      · rcases List.mem_append.1 hk with hk | hk
        · obtain ⟨m, hm⟩ := here k hk
          exact ⟨i, Nat.le_refl _, m, hm⟩
        · obtain ⟨j, hj, m, hm⟩ := u k hk
          exact ⟨j, Nat.le_of_succ_le hj, m, hm⟩
      · subst he
        obtain ⟨m, hm⟩ := here k hk
        obtain ⟨j, hj, m', hm'⟩ := u k hk'
        have h := List.append_cancel_left (hm.symm.trans hm')
        simp only [List.cons.injEq] at h
        exact absurd (inj h.1) (by omega)
end

/-- **The theorem.** The keys one walk places are pairwise distinct, for every workflow tree: no
    two ops the walk places share a structured key. -/
theorem walk_nodup (ops : List Op) : (walk [] Pos.fresh ops).2.Nodup :=
  (walk_ok [] Pos.fresh ops).2.2

end Effective.Keys
