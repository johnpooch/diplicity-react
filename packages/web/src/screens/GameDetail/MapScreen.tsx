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
          <Panel.Content>
            <GameMap />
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
