import React, { Suspense, useState } from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";
import { Bot, Share } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useRequiredParams } from "@/hooks";

import { QueryErrorBoundary } from "@/components/QueryErrorBoundary";
import { PrimaryButton, SecondaryButton } from "@/components/ui/role-buttons";
import { Skeleton } from "@/components/ui/skeleton";
import { GameDropdownMenu } from "@/components/GameDropdownMenu";
import { WithdrawGameAction } from "@/components/WithdrawGameAction";
import {
  useGameRetrieveSuspense,
  useGameMemberJoinCreate,
  useGameLeaveDestroy,
  useGamePhaseRetrieve,
  useUserRetrieveSuspense,
  getGameRetrieveQueryKey,
} from "@/api/generated/endpoints";
import { useGameVariant } from "@/hooks/useGameVariant";
import { getCurrentPhaseId } from "@/util";
import { ScreenHeader } from "@/components/ui/screen-header";
import { ScreenContainer } from "@/components/ui/screen-container";
import { ScreenFooter } from "@/components/ScreenFooter";
import { AddBotSheet } from "@/components/AddBotSheet";
import { GameInfoContent } from "@/components/GameInfoContent";
import { ExpandableMapPreview } from "@/components/ExpandableMapPreview";
import { useCheckNotificationPermission } from "@/hooks/useCheckNotificationPermission";
import { ShortGameJoinWarningDialog } from "@/components/ShortGameJoinWarningDialog";
import { LockedJoinTooltip } from "@/components/LockedJoinTooltip";
import { copyLink } from "@/utils/copyLink";
import { countPlayableNations } from "@/utils/playableNations";

const GameInfo: React.FC = () => {
  const { gameId } = useRequiredParams<{ gameId: string }>();

  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: game } = useGameRetrieveSuspense(gameId);
  const variant = useGameVariant(game);
  const { data: userProfile } = useUserRetrieveSuspense();
  const joinGameMutation = useGameMemberJoinCreate();
  const leaveGameMutation = useGameLeaveDestroy();
  const checkNotificationPermission = useCheckNotificationPermission();
  const [showJoinWarning, setShowJoinWarning] = useState(false);

  const currentPhaseId = getCurrentPhaseId(game);
  const { data: currentPhase } = useGamePhaseRetrieve(
    gameId,
    currentPhaseId ?? 0,
    { query: { enabled: !!currentPhaseId } }
  );

  const [addBotOpen, setAddBotOpen] = useState(false);

  const handleJoinGame = async () => {
    try {
      await joinGameMutation.mutateAsync({ gameId });
      await queryClient.invalidateQueries({
        queryKey: getGameRetrieveQueryKey(gameId),
      });
      toast.success("Game joined successfully");
      if (!game.sandbox) {
        checkNotificationPermission();
      }
    } catch {
      toast.error("Failed to join game");
    }
  };

  const handleClickJoinGame = () => {
    if (game.showShortGameJoinWarning) {
      setShowJoinWarning(true);
    } else {
      handleJoinGame();
    }
  };

  const handleLeaveGame = async () => {
    try {
      await leaveGameMutation.mutateAsync({ gameId });
      await queryClient.invalidateQueries({
        queryKey: getGameRetrieveQueryKey(gameId),
      });
      toast.success("Game left successfully");
    } catch {
      toast.error("Failed to leave game");
    }
  };

  const handleShare = () => copyLink(`/game/${gameId}`);

  const handlePlayerInfo = () => {
    navigate(`/player-info/${gameId}`);
  };

  const handleGameInfo = () => {
    navigate(`/game-info/${gameId}`);
  };

  const playableSeats = variant ? countPlayableNations(variant.nations) : 0;
  const openSeats = Math.max(0, playableSeats - game.members.length);
  const canAddBots =
    game.status === "pending" &&
    game.canManage &&
    userProfile.canCreateBotGames &&
    openSeats > 0;

  const joinButton =
    game.status !== "pending" ? null : game.canJoin ? (
      <PrimaryButton
        onClick={handleClickJoinGame}
        disabled={joinGameMutation.isPending}
        className="w-full"
      >
        Join game
      </PrimaryButton>
    ) : game.joinBlockedReason === "commitment_too_low" ? (
      <LockedJoinTooltip className="w-full">
        <PrimaryButton disabled className="w-full">
          Join game
        </PrimaryButton>
      </LockedJoinTooltip>
    ) : null;

  const pendingAction =
    game.status === "pending" &&
    !joinButton &&
    (game.canLeave || canAddBots) ? (
      <div className="flex flex-wrap gap-2 w-full sm:w-auto">
        {canAddBots && (
          <PrimaryButton
            onClick={() => setAddBotOpen(true)}
            className="flex-1 sm:flex-none"
          >
            <Bot className="size-4" />
            Add AI player
          </PrimaryButton>
        )}
        {game.canLeave && (
          <SecondaryButton
            onClick={handleLeaveGame}
            disabled={leaveGameMutation.isPending}
            className="flex-1 sm:flex-none"
          >
            Leave
          </SecondaryButton>
        )}
        <SecondaryButton className="flex-1 sm:flex-none" onClick={handleShare}>
          <Share className="size-4" />
          Share &amp; invite
        </SecondaryButton>
      </div>
    ) : null;

  return (
    <ScreenContainer>
      <ScreenHeader
        title="Game Info"
        actions={
          <GameDropdownMenu
            game={game}
            onNavigateToGameInfo={handleGameInfo}
            onNavigateToPlayerInfo={handlePlayerInfo}
          />
        }
      />
      <GameInfoContent pendingAction={pendingAction} />
      {variant && currentPhase ? (
        <div className="w-full overflow-hidden rounded-lg">
          <ExpandableMapPreview
            variant={variant}
            phase={currentPhase}
            style={{ width: "100%" }}
          />
        </div>
      ) : (
        <Skeleton className="w-full h-64 rounded-lg" />
      )}
      {game.canWithdraw && <WithdrawGameAction game={game} />}
      {canAddBots && (
        <AddBotSheet
          gameId={gameId}
          open={addBotOpen}
          onOpenChange={setAddBotOpen}
        />
      )}
      <ShortGameJoinWarningDialog
        open={showJoinWarning}
        onOpenChange={setShowJoinWarning}
        onConfirm={handleJoinGame}
      />
      <ScreenFooter>{joinButton}</ScreenFooter>
    </ScreenContainer>
  );
};

const GameInfoSuspense: React.FC = () => {
  return (
    <div className="w-full space-y-4">
      <QueryErrorBoundary>
        <Suspense fallback={<div></div>}>
          <GameInfo />
        </Suspense>
      </QueryErrorBoundary>
    </div>
  );
};

export { GameInfoSuspense as GameInfoScreen };
