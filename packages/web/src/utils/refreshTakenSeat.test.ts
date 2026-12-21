import { describe, it, expect } from "vitest";
import { QueryClient } from "@tanstack/react-query";
import {
  getGameOptionsRetrieveQueryKey,
  getGamePhaseStatesListQueryKey,
  getGameRetrieveQueryKey,
  getGamesListQueryKey,
} from "../api/generated/endpoints";
import { refreshTakenSeat } from "./refreshTakenSeat";

describe("refreshTakenSeat", () => {
  it("marks the game, games list, phase states and order options stale", async () => {
    const queryClient = new QueryClient();
    const gameKey = getGameRetrieveQueryKey("game-1");
    const gamesListKey = getGamesListQueryKey();
    const phaseStatesKey = getGamePhaseStatesListQueryKey("game-1");
    const optionsKey = getGameOptionsRetrieveQueryKey("game-1");
    const otherGamePhaseStatesKey = getGamePhaseStatesListQueryKey("game-2");
    [
      gameKey,
      gamesListKey,
      phaseStatesKey,
      optionsKey,
      otherGamePhaseStatesKey,
    ].forEach(queryKey => queryClient.setQueryData(queryKey, []));

    await refreshTakenSeat(queryClient, "game-1");

    expect(queryClient.getQueryState(gameKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(gamesListKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(phaseStatesKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(optionsKey)?.isInvalidated).toBe(true);
    expect(
      queryClient.getQueryState(otherGamePhaseStatesKey)?.isInvalidated
    ).toBe(false);
  });
});
