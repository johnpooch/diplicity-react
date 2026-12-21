import type { QueryClient } from "@tanstack/react-query";
import {
  getGameOptionsRetrieveQueryKey,
  getGamePhaseStatesListQueryKey,
  getGameRetrieveQueryKey,
  getGamesListQueryKey,
} from "../api/generated/endpoints";

export const refreshTakenSeat = (queryClient: QueryClient, gameId: string) =>
  Promise.all(
    [
      getGameRetrieveQueryKey(gameId),
      getGamesListQueryKey(),
      getGamePhaseStatesListQueryKey(gameId),
      getGameOptionsRetrieveQueryKey(gameId),
    ].map(queryKey => queryClient.invalidateQueries({ queryKey }))
  );
