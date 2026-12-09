import { Link } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Loader2 } from "lucide-react";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import {
  getUserRetrieveQueryKey,
  useUserRetrieveSuspense,
  useUserUpdatePartialUpdate,
} from "@/api/generated/endpoints";

export const EtiquetteGuideDialog: React.FC = () => {
  const queryClient = useQueryClient();
  const { data: userProfile } = useUserRetrieveSuspense();
  const updateProfileMutation = useUserUpdatePartialUpdate();

  const handleDismiss = async () => {
    try {
      const updated = await updateProfileMutation.mutateAsync({
        data: { etiquetteGuideSeen: true },
      });
      queryClient.setQueryData(getUserRetrieveQueryKey(), updated);
    } catch {
      toast.error("Failed to save. Please try again.");
    }
  };

  return (
    <AlertDialog open={userProfile.etiquetteGuideSeen === false}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Before you play</AlertDialogTitle>
          <AlertDialogDescription>
            A few things new players often miss.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <ul className="list-disc space-y-2 pl-5 text-sm">
          <li>Stabs are part of the game. Don't take them personally.</li>
          <li>
            Alliances are temporary. Today's ally may be tomorrow's rival.
          </li>
          <li>
            Play your position out. Abandoning or throwing your country spoils
            the game for everyone else.
          </li>
        </ul>
        <p className="text-sm text-muted-foreground">
          Read the{" "}
          <Link to="/code-of-conduct" className="text-primary hover:underline">
            Code of Conduct
          </Link>{" "}
          for what is and isn't allowed.
        </p>
        <AlertDialogFooter>
          <AlertDialogAction
            disabled={updateProfileMutation.isPending}
            onClick={handleDismiss}
          >
            {updateProfileMutation.isPending && (
              <Loader2 className="size-4 animate-spin" />
            )}
            Got it
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
};
