import React, { Suspense } from "react";
import { useNavigate } from "react-router";
import { QueryErrorBoundary } from "@/components/QueryErrorBoundary";
import { GameDetailAppBar } from "./AppBar";
import { Panel } from "@/components/Panel";
import { Skeleton } from "@/components/ui/skeleton";
import {
  PhaseStepperTitle,
  PhaseStepperStatus,
  PhaseStepperActions,
} from "@/components/PhaseStepper";
import { GameMap } from "@/components/GameMap";
import { ConfirmOrdersButton } from "@/components/ConfirmOrdersButton";
import { useRequiredParams } from "@/hooks";
import { countOrders } from "@/utils/orderCount";
import {
  areOrdersLockedForPhase,
  canEnterOrdersForPhase,
} from "@/utils/orderEntry";
import {
  useGameOrdersListSuspense,
  useGamePhaseRetrieveSuspense,
  useGamePhaseStatesListSuspense,
  useGameRetrieveSuspense,
} from "@/api/generated/endpoints";

const MapConfirmOrders: React.FC = () => {
  const { gameId, phaseId } = useRequiredParams<{
    gameId: string;
    phaseId: string;
  }>();
  const selectedPhase = Number(phaseId);

  const { data: game } = useGameRetrieveSuspense(gameId);
  const { data: phase } = useGamePhaseRetrieveSuspense(gameId, selectedPhase);
  const { data: phaseStates } = useGamePhaseStatesListSuspense(gameId);
  const { data: orders } = useGameOrdersListSuspense(gameId, selectedPhase);

  const members = Array.isArray(game.members) ? game.members : [];
  const currentMember = members.find(m => m.isCurrentUser);
  const isOrderingMember =
    currentMember !== undefined &&
    !currentMember.civilDisorder &&
    !currentMember.withdrawn &&
    !game.sandbox;
  const ordersLocked = areOrdersLockedForPhase(game, phase, selectedPhase);
  const showConfirm =
    isOrderingMember &&
    (canEnterOrdersForPhase(game, phase, selectedPhase) || ordersLocked);

  const count = countOrders(
    Array.isArray(phaseStates) ? phaseStates : [],
    Array.isArray(orders) ? orders : []
  );

  if (!showConfirm || !count) return null;

  return (
    <div className="absolute bottom-5 right-16 z-10">
      <ConfirmOrdersButton
        gameId={gameId}
        confirmed={game.phaseConfirmed}
        count={count}
        disabled={ordersLocked}
        className="shadow-lg"
      />
    </div>
  );
};

const MapScreen: React.FC = () => {
  const navigate = useNavigate();

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <GameDetailAppBar
        title={
          <>
            <PhaseStepperTitle />
            <PhaseStepperStatus />
          </>
        }
        rightButton={<PhaseStepperActions />}
        onNavigateBack={() => navigate("/")}
      />
      <div className="h-[5px] shrink-0" />
      <div className="flex-1 overflow-y-auto">
        <Panel>
          <Panel.Content className="relative">
            <GameMap />
            <Suspense fallback={null}>
              <MapConfirmOrders />
            </Suspense>
          </Panel.Content>
        </Panel>
      </div>
    </div>
  );
};

const MapScreenSkeleton: React.FC = () => (
  <div className="flex flex-col flex-1 min-h-0">
    <GameDetailAppBar title={<Skeleton className="h-5 w-40" />} />
    <div className="h-[5px] shrink-0" />
    <div className="flex-1 overflow-y-auto">
      <Panel>
        <Panel.Content>
          <Skeleton className="aspect-[4/3] w-full" />
        </Panel.Content>
      </Panel>
    </div>
  </div>
);

const MapScreenSuspense: React.FC = () => (
  <QueryErrorBoundary>
    <Suspense fallback={<MapScreenSkeleton />}>
      <MapScreen />
    </Suspense>
  </QueryErrorBoundary>
);

export { MapScreenSuspense as MapScreen };
