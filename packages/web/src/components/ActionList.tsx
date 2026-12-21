import { useState } from "react";
import { useNavigate, useParams } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { PrimaryButton, RowActionButton } from "@/components/ui/role-buttons";
import { Card, CardContent } from "@/components/ui/card";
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
import { ExtendDeadlineDialog } from "@/components/ExtendDeadlineDialog";
import { InfoButton } from "@/components/InfoButton";
import { ShortGameJoinWarningDialog } from "@/components/ShortGameJoinWarningDialog";
import { WithdrawDialog } from "@/components/WithdrawDialog";
import {
  ACTION_DISPLAY,
  BLOCKED_REASONS,
  confirmationFor,
  type ActionMember,
} from "@/components/actionDisplay";
import {
  useGameCloneToSandboxCreate,
  useGameDeleteDestroy,
  useGameExtendDeadlineUpdate,
  useGameKickDestroy,
  useGameLeaveDestroy,
  useGameMemberJoinCreate,
  useGameMemberWithdrawPartialUpdate,
  useGameMusterCreate,
  useGamePauseUpdate,
  useGameRecoverFromCivilDisorderCreate,
  useGameRetrieveSuspense,
  useGameUnpausePartialUpdate,
  getGameAddableUserListQueryKey,
  getGameMemberRetrieveQueryKey,
  getGamePhaseRetrieveQueryKey,
  getGamePhaseStatesListQueryKey,
  getGamePhasesListQueryKey,
  getGameRetrieveQueryKey,
  getGamesListQueryKey,
  BlockedReasonEnum,
  DurationEnum,
  MemberActionKeyEnum,
  WithdrawalReasonEnum,
} from "@/api/generated/endpoints";
import { useCheckNotificationPermission } from "@/hooks/useCheckNotificationPermission";
import { copyLink } from "@/utils/copyLink";
import { getNationPreferencePath } from "@/util";

interface Action {
  key: MemberActionKeyEnum;
  blockedReason: BlockedReasonEnum | null;
}

interface MutationInput {
  duration?: DurationEnum;
  reason?: WithdrawalReasonEnum;
}

interface ActionLists {
  primaryActions: React.ReactNode;
  rowActions: React.ReactNode;
}

interface ActionListProps {
  gameId: string;
  actions: readonly Action[];
  member?: ActionMember;
  onMemberGone?: () => void;
  children: (lists: ActionLists) => React.ReactNode;
}

export const ActionList: React.FC<ActionListProps> = ({
  gameId,
  actions,
  member,
  onMemberGone,
  children,
}) => {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { phaseId } = useParams<{ phaseId: string }>();
  const { data: game } = useGameRetrieveSuspense(gameId);
  const checkNotificationPermission = useCheckNotificationPermission();
  const [openDialog, setOpenDialog] = useState<MemberActionKeyEnum | null>(
    null
  );
  const [runningKey, setRunningKey] = useState<MemberActionKeyEnum | null>(
    null
  );

  const joinMutation = useGameMemberJoinCreate();
  const musterMutation = useGameMusterCreate();
  const leaveMutation = useGameLeaveDestroy();
  const withdrawMutation = useGameMemberWithdrawPartialUpdate();
  const reclaimMutation = useGameRecoverFromCivilDisorderCreate();
  const pauseMutation = useGamePauseUpdate();
  const unpauseMutation = useGameUnpausePartialUpdate();
  const extendDeadlineMutation = useGameExtendDeadlineUpdate();
  const kickMutation = useGameKickDestroy();
  const cloneMutation = useGameCloneToSandboxCreate();
  const deleteMutation = useGameDeleteDestroy();

  const memberGone = (key: MemberActionKeyEnum) =>
    key === "leave" || key === "remove_from_lobby";

  const mutate = async (key: MemberActionKeyEnum, input: MutationInput) => {
    switch (key) {
      case "join":
        await joinMutation.mutateAsync({ gameId });
        if (!game.sandbox) checkNotificationPermission();
        return;
      case "confirm_seat":
        return musterMutation.mutateAsync({ gameId });
      case "leave":
        await leaveMutation.mutateAsync({ gameId });
        navigate("/");
        return;
      case "withdraw":
        return withdrawMutation.mutateAsync({
          gameId,
          data: { reason: input.reason },
        });
      case "reclaim_seat":
        return reclaimMutation.mutateAsync({ gameId });
      case "pause":
        return pauseMutation.mutateAsync({ gameId });
      case "unpause":
        return unpauseMutation.mutateAsync({ gameId });
      case "extend_deadline":
        return extendDeadlineMutation.mutateAsync({
          gameId,
          data: { duration: input.duration ?? DurationEnum["24_hours"] },
        });
      case "clone_to_sandbox": {
        const sandbox = await cloneMutation.mutateAsync({ gameId, data: {} });
        navigate(`/game/${sandbox.id}`);
        return;
      }
      case "delete":
        await deleteMutation.mutateAsync({ gameId });
        navigate("/");
        return;
      case "remove_from_lobby":
      case "remove_from_game":
        return (
          member && kickMutation.mutateAsync({ gameId, memberId: member.id })
        );
    }
  };

  const invalidate = (key: MemberActionKeyEnum) => {
    const queryKeys: readonly unknown[][] = [
      [...getGameRetrieveQueryKey(gameId)],
      [...getGamesListQueryKey()],
      ...(member && !memberGone(key)
        ? [[...getGameMemberRetrieveQueryKey(gameId, member.id)]]
        : []),
      ...(key === "extend_deadline"
        ? [
            [...getGamePhasesListQueryKey(gameId)],
            ...(phaseId
              ? [[...getGamePhaseRetrieveQueryKey(gameId, Number(phaseId))]]
              : []),
          ]
        : []),
      ...(key === "reclaim_seat"
        ? [[...getGamePhaseStatesListQueryKey(gameId)]]
        : []),
      ...(key === "remove_from_lobby"
        ? [[...getGameAddableUserListQueryKey(gameId)]]
        : []),
    ];
    return Promise.all(
      queryKeys.map(queryKey => queryClient.invalidateQueries({ queryKey }))
    );
  };

  const runMutation = async (
    key: MemberActionKeyEnum,
    input: MutationInput = {}
  ) => {
    setOpenDialog(null);
    setRunningKey(key);
    const display = ACTION_DISPLAY[key];
    try {
      await mutate(key, input);
      if (memberGone(key)) onMemberGone?.();
      await invalidate(key);
      if (display.success) toast.success(display.success(member));
    } catch {
      toast.error(display.error);
    } finally {
      setRunningKey(null);
    }
  };

  const handleClick = (key: MemberActionKeyEnum) => {
    const replacePath = member && `/game/${gameId}/replace/${member.id}`;
    if (key === "edit_nation_preferences")
      navigate(getNationPreferencePath(gameId, phaseId));
    else if (key === "assign_nations") navigate(`/nation-assignment/${gameId}`);
    else if (key === "take_over" && replacePath) navigate(replacePath);
    else if (key === "share_replacement_link" && replacePath)
      copyLink(replacePath);
    else if (key === "extend_deadline" || key === "withdraw")
      setOpenDialog(key);
    else if (key === "join" && game.showShortGameJoinWarning)
      setOpenDialog(key);
    else if (confirmationFor(key, member, game)) setOpenDialog(key);
    else runMutation(key);
  };

  const confirmation = openDialog
    ? confirmationFor(openDialog, member, game)
    : null;
  const closeDialog = (open: boolean) => !open && setOpenDialog(null);
  const primaryActions = actions.filter(
    action => ACTION_DISPLAY[action.key].primary
  );
  const rowActions = actions.filter(
    action => !ACTION_DISPLAY[action.key].primary
  );
  const blockedInfo = (action: Action, className?: string) =>
    action.blockedReason && (
      <InfoButton
        label={ACTION_DISPLAY[action.key].label}
        ariaLabel={`Why can't I use ${ACTION_DISPLAY[action.key].label.toLowerCase()}?`}
        text={BLOCKED_REASONS[action.blockedReason]}
        className={className}
      />
    );

  const primaryList = primaryActions.length > 0 && (
    <div className="flex flex-1 flex-col gap-2">
      {primaryActions.map(action => {
        const display = ACTION_DISPLAY[action.key];
        return (
          <div key={action.key} className="flex items-center gap-3">
            <PrimaryButton
              className="flex-1"
              disabled={action.blockedReason !== null || runningKey !== null}
              onClick={() => handleClick(action.key)}
            >
              <display.icon />
              {display.label}
            </PrimaryButton>
            {blockedInfo(action)}
          </div>
        );
      })}
    </div>
  );

  const rowList = rowActions.length > 0 && (
    <Card className="overflow-hidden py-0">
      <CardContent className="flex flex-col divide-y p-0">
        {rowActions.map(action => {
          const display = ACTION_DISPLAY[action.key];
          return (
            <div key={action.key} className="flex items-center">
              <RowActionButton
                destructive={display.destructive}
                disabled={action.blockedReason !== null || runningKey !== null}
                onClick={() => handleClick(action.key)}
              >
                <display.icon />
                {display.label}
              </RowActionButton>
              {blockedInfo(action, "mr-4")}
            </div>
          );
        })}
      </CardContent>
    </Card>
  );

  return (
    <>
      {children({ primaryActions: primaryList, rowActions: rowList })}

      <AlertDialog open={confirmation !== null} onOpenChange={closeDialog}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{confirmation?.title}</AlertDialogTitle>
            <AlertDialogDescription>
              {confirmation?.description}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => openDialog && runMutation(openDialog)}
            >
              {confirmation?.confirmLabel}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <ExtendDeadlineDialog
        open={openDialog === "extend_deadline"}
        onOpenChange={closeDialog}
        onConfirm={duration => runMutation("extend_deadline", { duration })}
      />

      <WithdrawDialog
        open={openDialog === "withdraw"}
        onOpenChange={closeDialog}
        isFirstYear={game.isFirstYear}
        onConfirm={reason => runMutation("withdraw", { reason })}
      />

      <ShortGameJoinWarningDialog
        open={openDialog === "join"}
        onOpenChange={closeDialog}
        onConfirm={() => runMutation("join")}
      />
    </>
  );
};
