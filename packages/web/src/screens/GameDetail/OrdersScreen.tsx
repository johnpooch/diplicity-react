import React, { Suspense, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import {
  AlertTriangle,
  Trash2,
  CheckSquare,
  Play,
  SearchX,
  Star,
  Swords,
  LogOut,
  UserX,
  Handshake,
  Eye,
  ChevronRight,
  History,
  Hexagon,
  Merge,
  MoveUp,
  Plus,
  RedoDot,
  X,
  type LucideIcon,
} from "lucide-react";
import { toast } from "sonner";

import { QueryErrorBoundary } from "@/components/QueryErrorBoundary";
import { Badge } from "@/components/ui/badge";
import {
  IconButton,
  PrimaryButton,
  SecondaryButton,
} from "@/components/ui/role-buttons";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { ListItem, ListSection } from "@/components/ui/list";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { Notice } from "@/components/Notice";
import {
  NationFlag,
  findNationFlagUrl,
  findNationColor,
} from "@/components/NationFlag";
import { NationBadge } from "@/components/NationBadge";
import { ConfirmOrdersButton } from "@/components/ConfirmOrdersButton";
import { ActionList } from "@/components/ActionList";
import { GameDetailAppBar } from "./AppBar";
import { Panel } from "@/components/Panel";
import { Skeleton } from "@/components/ui/skeleton";
import {
  PhaseStepperTitle,
  PhaseStepperStatus,
  PhaseStepperActions,
} from "@/components/PhaseStepper";
import { useRequiredParams } from "@/hooks";
import {
  PhaseRetrieve,
  PhaseState,
  Province,
  Variant,
  useGameOrdersDeleteDestroy,
  useGameOrdersListSuspense,
  useGamePhaseRetrieveSuspense,
  useGamePhaseStatesListSuspense,
  useGameResolvePhaseCreate,
  useGameRetrieveSuspense,
  useGamesDrawProposalsListSuspense,
  useGamePhaseRevertUpdate,
  getGameRetrieveQueryKey,
  getGameOrdersListQueryKey,
  getGamePhaseRetrieveQueryKey,
  getGamePhasesListQueryKey,
  getGamePhaseStatesListQueryKey,
  getGameOptionsRetrieveQueryKey,
  Order,
  OrderTypeEnum,
  Member,
  Unit,
} from "@/api/generated/endpoints";
import { useGameVariant } from "@/hooks/useGameVariant";
import { countOrders } from "@/utils/orderCount";
import { refreshOrders } from "@/utils/refreshOrders";
import {
  areOrdersLockedForPhase,
  canEnterOrdersForPhase,
} from "@/utils/orderEntry";
import { cn } from "@/lib/utils";

type NationGroup = {
  nation: string;
  member: { isCurrentUser: boolean };
  items: Array<{
    province: Province;
    order?: Order;
    unit?: Unit;
  }>;
};

// A fleet on a named coast (e.g. "spa/nc") sits on the coast province, but the
// order source / orderable province is always the parent ("spa"). Match on
// either so the unit (and its type + coast name) is found.
const findUnitForProvince = (
  units: readonly Unit[],
  provinceId: string
): Unit | undefined => {
  const matches = (u: Unit) =>
    u.province.id === provinceId || u.province.parentId === provinceId;
  return units.find(u => matches(u) && u.dislodged) ?? units.find(matches);
};

// Mirror of findUnitForProvince, in reverse: a fleet on a named coast has
// order.source pointing at the parent province, not the coast itself.
const findOrderForUnit = (
  orders: readonly Order[],
  unit: Unit
): Order | undefined =>
  orders.find(
    o =>
      o.source.id === unit.province.id || o.source.id === unit.province.parentId
  );

const buildNationGroups = (
  isActivePhase: boolean,
  phaseStates: readonly PhaseState[],
  orders: readonly Order[],
  phase: PhaseRetrieve,
  members: readonly Member[]
): NationGroup[] => {
  if (isActivePhase) {
    return phaseStates
      .filter(ps => ps.orderableProvinces.length > 0)
      .map(ps => ({
        nation: ps.member.nation ?? "",
        member: ps.member,
        items: (ps.orderableProvinces as Province[]).map(province => ({
          province,
          order: orders.find(o => o.source.id === province.id),
          unit: findUnitForProvince(phase.units, province.id),
        })),
      }));
  }

  // A historical phase's units are its starting units, before that phase's
  // orders resolved — one row per unit, whether or not it received an order,
  // plus any order with no matching starting unit (a build, which creates a
  // unit that didn't exist yet at phase start).
  const nations = new Set([
    ...phase.units.map(u => u.nation.name),
    ...orders.map(o => o.nation.name),
  ]);

  return Array.from(nations).map(nation => {
    const member = members.find(m => m.nation === nation);
    if (!member && import.meta.env.DEV) {
      console.warn(`buildNationGroups: no member found for nation "${nation}"`);
    }

    const nationOrders = orders.filter(o => o.nation.name === nation);
    const unitItems = phase.units
      .filter(u => u.nation.name === nation)
      .map(unit => ({
        province: unit.province,
        order: findOrderForUnit(nationOrders, unit),
        unit,
      }));
    const orderedSourceIds = new Set(
      unitItems
        .map(item => item.order?.source.id)
        .filter((id): id is string => id !== undefined)
    );
    const buildItems = nationOrders
      .filter(order => !orderedSourceIds.has(order.source.id))
      .map(order => ({
        province: order.source,
        order,
        unit: findUnitForProvince(phase.units, order.source.id),
      }));

    return {
      nation,
      member: member ?? { isCurrentUser: false },
      items: [...unitItems, ...buildItems],
    };
  });
};

const orderIcons: Partial<Record<OrderTypeEnum, LucideIcon>> = {
  Move: MoveUp,
  MoveViaConvoy: MoveUp,
  Hold: Hexagon,
  Support: Merge,
  Convoy: RedoDot,
  Build: Plus,
  Disband: X,
};

const OrderMedia: React.FC<{ order?: Order; isActivePhase: boolean }> = ({
  order,
  isActivePhase,
}) => {
  const Icon = order ? orderIcons[order.orderType] : undefined;
  const isMissing = !order && isActivePhase;
  const isMissingHistorical = !order && !isActivePhase;

  return (
    <div
      className={cn(
        "relative flex size-12 shrink-0 items-center justify-center rounded-full border",
        !Icon && !isMissing && !isMissingHistorical && "border-dashed"
      )}
    >
      {Icon && <Icon className="size-5" aria-hidden />}
      {isMissing && (
        <>
          <Hexagon className="size-5 text-border" aria-hidden />
          <span className="absolute text-border" aria-hidden>
            !
          </span>
        </>
      )}
      {isMissingHistorical && (
        <>
          <Hexagon className="size-5" aria-hidden />
          <X className="absolute size-3" aria-hidden />
        </>
      )}
    </div>
  );
};

interface OrderWarningProps {
  warning: string;
}

const OrderWarning: React.FC<OrderWarningProps> = ({ warning }) => {
  const [isOpen, setIsOpen] = useState(false);

  return (
    <Tooltip open={isOpen} onOpenChange={setIsOpen}>
      <TooltipTrigger asChild>
        <span
          role="img"
          aria-label={warning}
          tabIndex={0}
          className="shrink-0 text-amber-600"
          onClick={event => {
            event.preventDefault();
            setIsOpen(true);
          }}
        >
          <AlertTriangle className="size-4" aria-hidden />
        </span>
      </TooltipTrigger>
      <TooltipContent className="max-w-xs">{warning}</TooltipContent>
    </Tooltip>
  );
};

const OrderRow: React.FC<{
  item: NationGroup["items"][number];
  isActivePhase: boolean;
  canDelete: boolean;
  deletePending: boolean;
  onDelete: () => void;
}> = ({ item, isActivePhase, canDelete, deletePending, onDelete }) => {
  const title =
    `${item.unit?.type ?? ""} ${item.unit?.province.name ?? item.province.name}`.trim();
  const resolutionStatus = !isActivePhase
    ? item.order?.resolution?.status
    : undefined;

  return (
    <ListItem
      leading={<OrderMedia order={item.order} isActivePhase={isActivePhase} />}
      title={title}
      subtitle={
        item.order ? (
          <span className="flex items-center gap-1">
            <span className="truncate">{item.order.summary}</span>
            {item.order.warning && (
              <OrderWarning warning={item.order.warning} />
            )}
          </span>
        ) : (
          "Order not provided"
        )
      }
      muted={!item.order && isActivePhase}
      trailing={
        resolutionStatus && (
          <span
            className={cn(
              "text-xs",
              resolutionStatus === "Succeeded"
                ? "text-green-600"
                : "text-red-600"
            )}
          >
            {resolutionStatus}
          </span>
        )
      }
      trailingAction={
        canDelete && item.order ? (
          <IconButton
            aria-label={`Delete order for ${title}`}
            disabled={deletePending}
            onClick={onDelete}
          >
            <Trash2 className="size-4" />
          </IconButton>
        ) : undefined
      }
    />
  );
};

const NationHeading: React.FC<{
  nation: string;
  flagUrl: string | null;
  nationColor: string | null;
  variantNations: Variant["nations"];
  isCurrentUser: boolean;
  supplyCenterCount: number;
  unitCount: number;
  collapsible: boolean;
  open: boolean;
  onToggle: () => void;
}> = ({
  nation,
  flagUrl,
  nationColor,
  variantNations,
  isCurrentUser,
  supplyCenterCount,
  unitCount,
  collapsible,
  open,
  onToggle,
}) => {
  const content = (
    <>
      <span className="flex min-w-0 items-center gap-2">
        {collapsible && (
          <ChevronRight
            className={cn(
              "size-4 shrink-0 transition-transform",
              open && "rotate-90"
            )}
            aria-hidden
          />
        )}
        <NationFlag
          flagUrl={flagUrl}
          alt={nation}
          size="sm"
          color={nationColor}
        />
        <span className="truncate">{nation}</span>
        {isCurrentUser && (
          <NationBadge nations={variantNations} nation={nation}>
            you
          </NationBadge>
        )}
      </span>
      <span className="flex shrink-0 items-center gap-2.5">
        <span className="flex items-center gap-1">
          <Star className="size-3.5" />
          {supplyCenterCount}
        </span>
        <span className="flex items-center gap-1">
          <Swords className="size-3.5" />
          {unitCount}
        </span>
      </span>
    </>
  );

  if (!collapsible) {
    return (
      <h2 className="flex items-center justify-between gap-3 text-sm font-medium text-muted-foreground">
        {content}
      </h2>
    );
  }

  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={open}
      className="flex w-full cursor-pointer items-center justify-between gap-3 rounded-md px-2 py-1.5 text-sm font-medium text-muted-foreground transition-colors hover:bg-sidebar-accent/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
    >
      {content}
    </button>
  );
};

const NationOrdersSections: React.FC<{
  nationGroups: NationGroup[];
  variant: Variant;
  isActivePhase: boolean;
  canModifyOrders: boolean;
  deletePending: boolean;
  onDeleteOrder: (sourceId: string) => void;
  getSupplyCenterCount: (nation: string) => number;
  getUnitCount: (nation: string) => number;
}> = ({
  nationGroups,
  variant,
  isActivePhase,
  canModifyOrders,
  deletePending,
  onDeleteOrder,
  getSupplyCenterCount,
  getUnitCount,
}) => {
  const collapsible = nationGroups.length > 1;
  const orderedGroups = [...nationGroups].sort(
    (a, b) => Number(b.member.isCurrentUser) - Number(a.member.isCurrentUser)
  );
  const [openNations, setOpenNations] = useState<string[]>(() =>
    nationGroups.filter(g => g.member.isCurrentUser).map(g => g.nation)
  );

  const toggleNation = (nation: string) => {
    setOpenNations(current =>
      current.includes(nation)
        ? current.filter(n => n !== nation)
        : [...current, nation]
    );
  };

  return (
    <div className="flex flex-col gap-3">
      {orderedGroups.map(({ nation, member, items }) => {
        const open = !collapsible || openNations.includes(nation);
        return (
          <div key={nation} className="flex flex-col gap-2">
            <NationHeading
              nation={nation}
              flagUrl={findNationFlagUrl(variant.nations, nation)}
              nationColor={findNationColor(variant.nations, nation)}
              variantNations={variant.nations}
              isCurrentUser={collapsible && member.isCurrentUser}
              supplyCenterCount={getSupplyCenterCount(nation)}
              unitCount={getUnitCount(nation)}
              collapsible={collapsible}
              open={open}
              onToggle={() => toggleNation(nation)}
            />
            {open && (
              <ListSection>
                {items.map(item => (
                  <OrderRow
                    key={item.province.id}
                    item={item}
                    isActivePhase={isActivePhase}
                    canDelete={canModifyOrders}
                    deletePending={deletePending}
                    onDelete={() => onDeleteOrder(item.province.id)}
                  />
                ))}
              </ListSection>
            )}
          </div>
        );
      })}
    </div>
  );
};

const DrawProposalsBadge: React.FC<{
  gameId: string;
  currentMemberId?: number;
}> = ({ gameId, currentMemberId }) => {
  const { data: proposals } = useGamesDrawProposalsListSuspense(gameId);
  if (currentMemberId === undefined) return null;
  const count = proposals.filter(
    p =>
      p.status === "pending" && p.myVote !== null && p.myVote.accepted === null
  ).length;
  if (count === 0) return null;
  return (
    <Badge
      variant="destructive"
      className="absolute -top-1 -right-1 h-4 w-4 p-0 justify-center text-[10px]"
    >
      {count}
    </Badge>
  );
};

interface RevertPhaseButtonProps {
  gameId: string;
  phase: PhaseRetrieve;
}

const RevertPhaseButton: React.FC<RevertPhaseButtonProps> = ({
  gameId,
  phase,
}) => {
  const [showConfirmation, setShowConfirmation] = useState(false);
  const queryClient = useQueryClient();
  const revertPhaseMutation = useGamePhaseRevertUpdate();

  const handleRevert = async () => {
    setShowConfirmation(false);
    try {
      await revertPhaseMutation.mutateAsync({ gameId, phaseId: phase.id });
      [
        getGameRetrieveQueryKey(gameId),
        getGamePhasesListQueryKey(gameId),
        getGamePhaseRetrieveQueryKey(gameId, phase.id),
        getGameOrdersListQueryKey(gameId, phase.id),
        getGamePhaseStatesListQueryKey(gameId),
        getGameOptionsRetrieveQueryKey(gameId),
      ].forEach(queryKey => queryClient.invalidateQueries({ queryKey }));
    } catch {
      toast.error("Failed to revert phase");
    }
  };

  return (
    <>
      <SecondaryButton
        disabled={revertPhaseMutation.isPending}
        onClick={() => setShowConfirmation(true)}
      >
        <History className="size-4" />
        Revert to this phase
      </SecondaryButton>

      <AlertDialog open={showConfirmation} onOpenChange={setShowConfirmation}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Revert to {phase.name}</AlertDialogTitle>
            <AlertDialogDescription>
              All later phases will be permanently deleted.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={handleRevert}>Revert</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
};

const OrdersScreen: React.FC = () => {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { gameId, phaseId } = useRequiredParams<{
    gameId: string;
    phaseId: string;
  }>();
  const selectedPhase = Number(phaseId);

  const { data: game } = useGameRetrieveSuspense(gameId);
  const { data: phase } = useGamePhaseRetrieveSuspense(gameId, selectedPhase);
  const { data: orders } = useGameOrdersListSuspense(gameId, selectedPhase);
  const variant = useGameVariant(game);
  const { data: phaseStates } = useGamePhaseStatesListSuspense(gameId);

  const deleteOrderMutation = useGameOrdersDeleteDestroy();
  const resolvePhaseMutation = useGameResolvePhaseCreate();

  if (!variant) {
    return (
      <div className="flex-1 flex items-center justify-center">
        <div className="animate-pulse text-muted-foreground"></div>
      </div>
    );
  }

  const isActivePhase =
    phase.status === "active" || phase.status === "finalizing";
  const members = Array.isArray(game.members) ? game.members : [];
  const safeOrders = Array.isArray(orders) ? orders : [];
  const safePhaseStates = Array.isArray(phaseStates) ? phaseStates : [];
  const currentMember = members.find(m => m.isCurrentUser);
  const isSpectator = !currentMember;
  const isCurrentMemberInCivilDisorder = currentMember?.civilDisorder ?? false;
  const isCurrentMemberWithdrawn = currentMember?.withdrawn ?? false;
  const isOrderingMember =
    !isSpectator &&
    !isCurrentMemberInCivilDisorder &&
    !isCurrentMemberWithdrawn;
  const canModifyOrders =
    isOrderingMember && canEnterOrdersForPhase(game, phase, selectedPhase);
  const ordersLocked =
    isOrderingMember && areOrdersLockedForPhase(game, phase, selectedPhase);

  const getSupplyCenterCount = (nation: string) => {
    return phase.supplyCenters.filter(sc => sc.nation.name === nation).length;
  };

  const getUnitCount = (nation: string) => {
    return phase.units.filter(u => u.nation.name === nation).length;
  };

  const handleDeleteOrder = async (sourceId: string) => {
    try {
      await deleteOrderMutation.mutateAsync({ gameId, sourceId });
      refreshOrders(queryClient, gameId, selectedPhase);
      toast.success("Order deleted");
    } catch {
      toast.error("Failed to delete order");
    }
  };

  const handleResolvePhase = async () => {
    try {
      const result = await resolvePhaseMutation.mutateAsync({ gameId });
      queryClient.invalidateQueries({
        queryKey: getGameOptionsRetrieveQueryKey(gameId),
      });
      toast.success("Phase resolved");
      navigate(`/game/${gameId}/phase/${result.id}/orders`);
    } catch {
      toast.error("Failed to resolve phase");
    }
  };

  const nationGroups = buildNationGroups(
    isActivePhase,
    safePhaseStates,
    safeOrders,
    phase,
    members
  );
  const hasContent = nationGroups.length > 0;

  const isStartedGame =
    game.status === "active" ||
    game.status === "completed" ||
    game.status === "abandoned";
  const showDrawProposalsButton = !game.sandbox && isStartedGame;

  const handleNavigateToDrawProposals = () => {
    navigate(`/game/${gameId}/phase/${phaseId}/draw-proposals`);
  };

  const canRevertToPhase =
    game.sandbox && game.status === "active" && !isSpectator && !isActivePhase;

  const rightFooterButton = (() => {
    if (canRevertToPhase)
      return <RevertPhaseButton gameId={gameId} phase={phase} />;
    if (!canModifyOrders && !ordersLocked) return null;
    if (game.sandbox)
      return (
        <PrimaryButton
          disabled={resolvePhaseMutation.isPending}
          onClick={handleResolvePhase}
        >
          <Play className="size-4" />
          Resolve phase
        </PrimaryButton>
      );
    if (hasContent)
      return (
        <ConfirmOrdersButton
          gameId={gameId}
          confirmed={game.phaseConfirmed}
          count={countOrders(safePhaseStates, safeOrders)}
          disabled={ordersLocked}
        />
      );
    return (
      <PrimaryButton disabled>
        <CheckSquare className="size-4" />
        Confirmed
      </PrimaryButton>
    );
  })();

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <GameDetailAppBar
        title={<PhaseStepperTitle />}
        rightButton={<PhaseStepperActions />}
        onNavigateBack={() => navigate("/")}
      />
      <div className="flex-1 overflow-y-auto">
        <Panel>
          <Panel.Content className="flex flex-col gap-4 px-3 py-4 md:p-2">
            <PhaseStepperStatus />
            {isCurrentMemberInCivilDisorder ? (
              <Notice
                icon={UserX}
                title="Civil Disorder"
                message="You have left this game. Your units hold each turn and your seat is open for another player."
                className="h-full"
              />
            ) : isCurrentMemberWithdrawn ? (
              <Notice
                icon={LogOut}
                title="Withdrawn"
                message="You have withdrawn from this game. Your units hold each turn and your seat is open for another player."
                className="h-full"
              />
            ) : !hasContent && !isActivePhase ? (
              <Notice
                icon={SearchX}
                title="No orders created"
                message="No orders were created by any nation in this phase."
                className="h-full"
              />
            ) : !hasContent && isSpectator ? (
              <Notice
                icon={Eye}
                title="Spectating"
                message="You are not playing in this game. Orders become visible once the phase resolves."
                className="h-full"
              />
            ) : !hasContent ? (
              <section className="flex flex-col gap-2">
                <NationHeading
                  nation={currentMember?.nation ?? ""}
                  flagUrl={findNationFlagUrl(
                    variant.nations,
                    currentMember?.nation
                  )}
                  nationColor={findNationColor(
                    variant.nations,
                    currentMember?.nation
                  )}
                  variantNations={variant.nations}
                  isCurrentUser={false}
                  supplyCenterCount={getSupplyCenterCount(
                    currentMember?.nation ?? ""
                  )}
                  unitCount={getUnitCount(currentMember?.nation ?? "")}
                  collapsible={false}
                  open
                  onToggle={() => {}}
                />
                <div className="px-1 py-6">
                  <p className="font-semibold leading-tight">
                    No orders required
                  </p>
                  <p className="mt-1 text-sm text-muted-foreground">
                    You do not need to submit any orders during this phase.
                  </p>
                </div>
              </section>
            ) : (
              <NationOrdersSections
                key={phaseId}
                nationGroups={nationGroups}
                variant={variant}
                isActivePhase={isActivePhase}
                canModifyOrders={canModifyOrders}
                deletePending={deleteOrderMutation.isPending}
                onDeleteOrder={handleDeleteOrder}
                getSupplyCenterCount={getSupplyCenterCount}
                getUnitCount={getUnitCount}
              />
            )}
          </Panel.Content>

          {isCurrentMemberInCivilDisorder && game.ordersActions.length > 0 && (
            <Panel.Footer>
              <div className="flex flex-1 flex-col gap-4">
                <ActionList gameId={gameId} actions={game.ordersActions}>
                  {({ primaryActions, rowActions }) => (
                    <>
                      {primaryActions}
                      {rowActions}
                    </>
                  )}
                </ActionList>
              </div>
            </Panel.Footer>
          )}

          {!isCurrentMemberInCivilDisorder &&
            !isCurrentMemberWithdrawn &&
            (rightFooterButton || showDrawProposalsButton) && (
              <Panel.Footer>
                <div className="flex w-full items-center">
                  <div className="flex-1">
                    {showDrawProposalsButton && (
                      <SecondaryButton
                        onClick={handleNavigateToDrawProposals}
                        className="relative"
                      >
                        <Handshake className="size-4" />
                        Draw proposals
                        <Suspense fallback={null}>
                          <DrawProposalsBadge
                            gameId={gameId}
                            currentMemberId={currentMember?.id}
                          />
                        </Suspense>
                      </SecondaryButton>
                    )}
                  </div>
                  {rightFooterButton}
                </div>
              </Panel.Footer>
            )}
        </Panel>
      </div>
    </div>
  );
};

const OrdersScreenSkeleton: React.FC = () => (
  <div className="flex flex-col flex-1 min-h-0">
    <GameDetailAppBar title={<Skeleton className="h-5 w-40" />} />
    <div className="flex-1 overflow-y-auto">
      <Panel>
        <Panel.Content className="flex flex-col gap-4 px-3 py-4 md:p-2">
          {[0, 1, 2].map(index => (
            <div key={index} className="flex items-center gap-3">
              <Skeleton className="size-10 rounded-full" />
              <div className="flex flex-1 flex-col gap-2">
                <Skeleton className="h-4 w-32" />
                <Skeleton className="h-4 w-48" />
              </div>
            </div>
          ))}
        </Panel.Content>
      </Panel>
    </div>
  </div>
);

const OrdersScreenSuspense: React.FC = () => (
  <QueryErrorBoundary>
    <Suspense fallback={<OrdersScreenSkeleton />}>
      <OrdersScreen />
    </Suspense>
  </QueryErrorBoundary>
);

export { OrdersScreenSuspense as OrdersScreen };
