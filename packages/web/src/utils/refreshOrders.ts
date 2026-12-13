import type { QueryClient } from "@tanstack/react-query";
import {
  getGameOrdersListQueryKey,
  getGamePhaseStatesListQueryKey,
} from "../api/generated/endpoints";

export const refreshOrders = (
  queryClient: QueryClient,
  gameId: string,
  phaseId: number
) =>
  Promise.all([
    queryClient.invalidateQueries({
      queryKey: getGameOrdersListQueryKey(gameId, phaseId),
    }),
    queryClient.invalidateQueries({
      queryKey: getGamePhaseStatesListQueryKey(gameId),
    }),
  ]);
