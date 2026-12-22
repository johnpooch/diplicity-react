import React, { useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { useRequiredParams } from "@/hooks";
import { Map, Gavel, MessageCircle, Users, Info, Trophy } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
  SidebarInset,
  SidebarProvider,
} from "@/components/ui/sidebar";
import { DiplicityLogo } from "@/components/DiplicityLogo";
import { Navigation } from "@/components/Navigation";
import { GameMap } from "@/components/GameMap";
import { SafeAreaView } from "@/components/SafeAreaView";
import { OfflineBanner } from "@/components/OfflineBanner";
import { useIsMobile } from "@/hooks/use-mobile";
import {
  useGameRetrieve,
  getGameRetrieveQueryOptions,
  getGameOptionsRetrieveQueryOptions,
  getGameOrdersListQueryOptions,
  getGamePhaseRetrieveQueryOptions,
  getGamePhasesListQueryOptions,
  getGamePhaseStatesListQueryOptions,
  getGamesDrawProposalsListQueryOptions,
  getGameOptionsRetrieveQueryKey,
  getGameOrdersListQueryKey,
  getGamePhaseRetrieveQueryKey,
  getGamePhasesListQueryKey,
  getGamePhaseStatesListQueryKey,
} from "@/api/generated/endpoints";
import { isFinishedGameStatus, isUnstartedGameStatus } from "@/util";

const GAME_POLL_INTERVAL_MS = 30000;

const navigationItems = [
  { label: "Map", icon: Map, path: "/game/:gameId/phase/:phaseId" },
  { label: "Orders", icon: Gavel, path: "/game/:gameId/phase/:phaseId/orders" },
  {
    label: "Chat",
    icon: MessageCircle,
    path: "/game/:gameId/phase/:phaseId/chat",
  },
  {
    label: "Players",
    icon: Users,
    path: "/game/:gameId/phase/:phaseId/player-info",
  },
  { label: "Info", icon: Info, path: "/game/:gameId/phase/:phaseId/game-info" },
];

interface GameDetailLayoutProps {
  children: React.ReactNode;
  className?: string;
}

const GameDetailLayout: React.FC<GameDetailLayoutProps> = ({
  children,
  className,
}) => {
  const navigate = useNavigate();
  const location = useLocation();
  const { gameId, phaseId } = useRequiredParams<{
    gameId: string;
    phaseId: string;
  }>();
  const [isPanelCollapsed, setIsPanelCollapsed] = useState(false);
  const isMobile = useIsMobile();

  const { data: game } = useGameRetrieve(gameId, {
    query: {
      refetchInterval: query =>
        query.state.data?.status === "active" ? GAME_POLL_INTERVAL_MS : false,
      refetchOnWindowFocus: query =>
        query.state.data?.status === "active" ? "always" : false,
    },
  });

  const queryClient = useQueryClient();

  useEffect(() => {
    const selectedPhaseId = Number(phaseId);
    void Promise.all([
      queryClient.prefetchQuery(getGameRetrieveQueryOptions(gameId)),
      queryClient.prefetchQuery(
        getGamePhaseRetrieveQueryOptions(gameId, selectedPhaseId)
      ),
      queryClient.prefetchQuery(
        getGameOrdersListQueryOptions(gameId, selectedPhaseId)
      ),
      queryClient.prefetchQuery(getGameOptionsRetrieveQueryOptions(gameId)),
      queryClient.prefetchQuery(getGamePhaseStatesListQueryOptions(gameId)),
      queryClient.prefetchQuery(getGamePhasesListQueryOptions(gameId)),
      queryClient.prefetchQuery(getGamesDrawProposalsListQueryOptions(gameId)),
    ]);
  }, [gameId, phaseId, queryClient]);

  const currentPhaseId = game?.currentPhaseId;
  const status = game?.status;
  const currentPhaseStatus = game?.currentPhaseStatus;
  const sandbox = game?.sandbox;
  const { pathname, search } = location;
  const observedGameRef = useRef<{
    gameId: string;
    currentPhaseId: number | null;
    status: string;
    currentPhaseStatus: string | null;
  } | null>(null);

  useEffect(() => {
    if (
      currentPhaseId === undefined ||
      status === undefined ||
      currentPhaseStatus === undefined
    )
      return;
    const previous = observedGameRef.current;
    observedGameRef.current = {
      gameId,
      currentPhaseId,
      status,
      currentPhaseStatus,
    };
    if (
      !previous ||
      previous.gameId !== gameId ||
      (previous.currentPhaseId === currentPhaseId &&
        previous.status === status &&
        previous.currentPhaseStatus === currentPhaseStatus)
    ) {
      return;
    }
    const affectedPhaseIds = [
      ...new Set([previous.currentPhaseId, currentPhaseId]),
    ].filter((id): id is number => id !== null);

    const queryKeys = [
      getGamePhaseStatesListQueryKey(gameId),
      getGameOptionsRetrieveQueryKey(gameId),
      getGamePhasesListQueryKey(gameId),
      ...affectedPhaseIds.flatMap(id => [
        getGamePhaseRetrieveQueryKey(gameId, id),
        getGameOrdersListQueryKey(gameId, id),
      ]),
    ];

    void Promise.all(
      queryKeys.map(queryKey => queryClient.invalidateQueries({ queryKey }))
    );

    if (
      !sandbox &&
      currentPhaseId !== null &&
      currentPhaseId !== previous.currentPhaseId &&
      previous.currentPhaseId === Number(phaseId)
    ) {
      const suffix = pathname.slice(`/game/${gameId}/phase/${phaseId}`.length);
      navigate(`/game/${gameId}/phase/${currentPhaseId}${suffix}${search}`, {
        replace: true,
      });
    }
  }, [
    gameId,
    phaseId,
    currentPhaseId,
    status,
    currentPhaseStatus,
    sandbox,
    pathname,
    search,
    navigate,
    queryClient,
  ]);

  const [searchParams] = useSearchParams();

  const navItems = useMemo(() => {
    const unstarted = isUnstartedGameStatus(game?.status ?? "");
    const items = navigationItems.filter(
      item =>
        !(game?.sandbox && item.label === "Chat") &&
        !(unstarted && item.label === "Orders")
    );
    const searchParamsStr = searchParams.toString();
    const chatBasePath = `/game/${gameId}/phase/${phaseId}/chat`;
    const isInChatChannel = location.pathname.startsWith(chatBasePath + "/");
    return items.map(item => {
      const isResultsItem =
        item.label === "Players" && isFinishedGameStatus(game?.status ?? "");
      const basePath = item.path
        .replace(":gameId", gameId)
        .replace(":phaseId", phaseId);
      const badge =
        (item.label === "Chat" &&
          game?.totalUnreadMessageCount &&
          game.totalUnreadMessageCount > 0) ||
        (item.label === "Orders" &&
          (game?.orderStatus === "orders_required" ||
            game?.orderStatus === "orders_not_confirmed"))
          ? "•"
          : undefined;
      let path: string;
      if (item.label === "Chat" && isInChatChannel) {
        const params = new URLSearchParams(searchParams);
        params.delete("channelId");
        const paramsStr = params.toString();
        path = paramsStr ? `${chatBasePath}?${paramsStr}` : chatBasePath;
      } else {
        path = searchParamsStr ? `${basePath}?${searchParamsStr}` : basePath;
      }
      const isActive =
        item.label === "Chat"
          ? location.pathname === chatBasePath ||
            location.pathname.startsWith(chatBasePath + "/")
          : location.pathname === basePath;
      return {
        ...item,
        label: isResultsItem ? "Results" : item.label,
        icon: isResultsItem ? Trophy : item.icon,
        path,
        isActive,
        badge,
      };
    });
  }, [
    gameId,
    phaseId,
    searchParams,
    location.pathname,
    game?.totalUnreadMessageCount,
    game?.sandbox,
    game?.orderStatus,
    game?.status,
  ]);

  // Filter out Map for desktop sidebar since map is already visible in right
  // panel. Unlike the bottom nav, the sidebar Chat icon should return to the
  // channel list rather than resuming the last channel, since the map is
  // always visible alongside the chat in the desktop layout.
  const sidebarNavItems = useMemo(() => {
    const params = new URLSearchParams(searchParams);
    params.delete("channelId");
    const paramsStr = params.toString();
    const chatBasePath = `/game/${gameId}/phase/${phaseId}/chat`;
    return navItems
      .filter(item => item.label !== "Map")
      .map(item =>
        item.label === "Chat"
          ? {
              ...item,
              path: paramsStr ? `${chatBasePath}?${paramsStr}` : chatBasePath,
            }
          : item
      );
  }, [navItems, searchParams, gameId, phaseId]);

  const bottomClasses = cn("border-t bg-background", "block md:hidden");

  return (
    <SidebarProvider>
      <SafeAreaView
        className={cn("flex flex-col h-dvh w-full overflow-hidden", className)}
      >
        <OfflineBanner />
        <div className="flex items-stretch flex-1 min-h-0 w-full">
          {/* Left Sidebar - Icons only */}
          <Sidebar
            collapsible="none"
            className="hidden w-[72px] px-3 py-6 md:flex"
          >
            <SidebarHeader className="p-0">
              <Link
                to="/"
                aria-label="Home"
                className="flex w-full justify-center"
              >
                <DiplicityLogo />
              </Link>
            </SidebarHeader>
            <SidebarContent className="justify-center">
              <Navigation
                items={sidebarNavItems}
                variant="compact"
                onItemClick={path => {
                  const item = sidebarNavItems.find(i => i.path === path);
                  if (item?.isActive && !isPanelCollapsed) {
                    setIsPanelCollapsed(true);
                  } else {
                    setIsPanelCollapsed(false);
                    navigate(path);
                  }
                }}
                className="w-full p-0"
              />
            </SidebarContent>
            <SidebarFooter className="p-0">
              <div className="size-8" aria-hidden />
            </SidebarFooter>
          </Sidebar>

          {/* Main Content Area - Fixed width on desktop */}
          <SidebarInset
            className={cn(
              "@container flex min-w-0 min-h-0 flex-col bg-sidebar",
              isPanelCollapsed ? "md:hidden" : "md:w-[400px] md:flex-none"
            )}
          >
            {children}
          </SidebarInset>

          {/* Right Panel - GameMap (desktop only) */}
          {!isMobile && (
            <div className="flex flex-1 border-l overflow-hidden bg-muted">
              <GameMap />
            </div>
          )}
        </div>

        {/* Bottom Navigation - Mobile only */}
        <div className={bottomClasses}>
          <Navigation
            items={navItems}
            variant="bottom"
            onItemClick={path => navigate(path)}
          />
        </div>
      </SafeAreaView>
    </SidebarProvider>
  );
};

export { GameDetailLayout };
export type { GameDetailLayoutProps };
