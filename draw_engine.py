"""Motor de sorteio para Amigo Secreto com suporte a restrições."""

from __future__ import annotations

import random
from typing import Iterable, Sequence


class DrawError(ValueError):
    """Erro lançado quando não é possível gerar um sorteio válido."""


def _build_allowed_map(
    participant_ids: Sequence[int],
    restricted_pairs: Iterable[tuple[int, int]],
) -> dict[int, list[int]]:
    id_set = set(participant_ids)
    forbidden: dict[int, set[int]] = {pid: {pid} for pid in participant_ids}

    for a, b in restricted_pairs:
        if a in id_set and b in id_set and a != b:
            forbidden[a].add(b)
            forbidden[b].add(a)

    return {
        pid: [other for other in participant_ids if other not in forbidden[pid]]
        for pid in participant_ids
    }


def _solve_backtracking(
    participant_ids: Sequence[int],
    allowed: dict[int, list[int]],
    rng: random.Random,
) -> dict[int, int] | None:
    """Resolve o emparelhamento perfeito usando MRV + ordenação aleatória."""
    unassigned_givers = set(participant_ids)
    used_receivers: set[int] = set()
    assignment: dict[int, int] = {}

    # Embaralha as listas de candidatos para garantir sorteio imprevisível
    shuffled_allowed = {
        pid: rng.sample(candidates, len(candidates))
        for pid, candidates in allowed.items()
    }

    def backtrack() -> bool:
        if not unassigned_givers:
            return True

        # Heurística MRV: escolhe quem tem menos opções válidas restantes
        best_giver = None
        best_candidates: list[int] | None = None

        for giver in unassigned_givers:
            candidates = [
                r for r in shuffled_allowed[giver] if r not in used_receivers
            ]
            if not candidates:
                return False
            if best_candidates is None or len(candidates) < len(best_candidates):
                best_giver = giver
                best_candidates = candidates
                if len(best_candidates) == 1:
                    break

        assert best_giver is not None and best_candidates is not None
        unassigned_givers.remove(best_giver)

        for receiver in best_candidates:
            assignment[best_giver] = receiver
            used_receivers.add(receiver)
            if backtrack():
                return True
            used_receivers.remove(receiver)
            del assignment[best_giver]

        unassigned_givers.add(best_giver)
        return False

    if backtrack():
        return assignment
    return None


def run_draw(
    participant_ids: Sequence[int],
    restricted_pairs: Iterable[tuple[int, int]] = (),
    *,
    previous_assignment: dict[int, int] | None = None,
    rng: random.Random | None = None,
) -> dict[int, int]:
    """Gera um sorteio válido de Amigo Secreto.

    Regras garantidas:
    - Cada participante tira exatamente uma pessoa e é tirado por exatamente uma.
    - Ninguém tira a si mesmo.
    - Nenhum par em `restricted_pairs` é sorteado (em nenhuma direção).
    """
    unique_ids = list(dict.fromkeys(participant_ids))
    if len(unique_ids) < 3:
        raise DrawError(
            "Adicione pelo menos 3 participantes para realizar o sorteio."
        )

    allowed = _build_allowed_map(unique_ids, restricted_pairs)

    for pid, candidates in allowed.items():
        if not candidates:
            raise DrawError(
                "Não foi possível sortear: um dos participantes tem restrições "
                "com todas as outras pessoas."
            )

    generator = rng or random.SystemRandom()

    # Tenta gerar uma combinação diferente da anterior quando for um novo sorteio
    attempts = 5 if previous_assignment else 1
    last_solution: dict[int, int] | None = None

    for _ in range(attempts):
        # Caminho rápido: amostragem aleatória pura para distribuição uniforme
        solution: dict[int, int] | None = None
        allowed_sets = {pid: set(cands) for pid, cands in allowed.items()}
        for _sample in range(120):
            receivers = list(unique_ids)
            generator.shuffle(receivers)
            if all(r in allowed_sets[g] for g, r in zip(unique_ids, receivers)):
                solution = dict(zip(unique_ids, receivers))
                break

        if solution is None:
            solution = _solve_backtracking(unique_ids, allowed, generator)

        if solution is None:
            raise DrawError(
                "As restrições atuais tornam o sorteio matematicamente "
                "impossível. Remova uma restrição ou adicione mais participantes."
            )

        last_solution = solution
        if previous_assignment is None or solution != previous_assignment:
            return solution

    assert last_solution is not None
    return last_solution
