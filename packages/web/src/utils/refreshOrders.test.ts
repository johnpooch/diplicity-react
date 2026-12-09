import { describe, it, expect } from "vitest";
import { QueryClient } from "@tanstack/react-query";
import {
  getGameOrdersListQueryKey,
  getGamePhaseStatesListQueryKey,
} from "../api/generated/endpoints";
import { refreshOrders } from "./refreshOrders";

describe("refreshOrders", () => {
  it("marks the phase's order list and the phase states stale", async () => {
    const queryClient = new QueryClient();
    const ordersKey = getGameOrdersListQueryKey("game-1", 4);
    const otherPhaseOrdersKey = getGameOrdersListQueryKey("game-1", 3);
    const phaseStatesKey = getGamePhaseStatesListQueryKey("game-1");
    [ordersKey, otherPhaseOrdersKey, phaseStatesKey].forEach(queryKey =>
      queryClient.setQueryData(queryKey, [])
    );

    await refreshOrders(queryClient, "game-1", 4);

    expect(queryClient.getQueryState(ordersKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(phaseStatesKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(otherPhaseOrdersKey)?.isInvalidated).toBe(
      false
    );
  });
});
