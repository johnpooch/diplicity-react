import React from "react";
import { useNavigate } from "react-router";
import { PrimaryButton } from "@/components/ui/role-buttons";
import { deepLinkStorage } from "@/deepLink";

const DeleteAccountInfo: React.FC = () => {
  const navigate = useNavigate();

  const handleLogIn = () => {
    deepLinkStorage.setPendingPath("/delete-account");
    navigate("/");
  };

  return (
    <article className="prose prose-neutral dark:prose-invert max-w-none">
      <h1>Delete your Diplicity account</h1>
      <p>You can delete your Diplicity account from the app at any time.</p>
      <ol>
        <li>Log in to Diplicity.</li>
        <li>
          Open <strong>Account</strong> and choose{" "}
          <strong>Delete account</strong>.
        </li>
        <li>
          Type <code>delete</code> to confirm, then choose{" "}
          <strong>Delete Account</strong>.
        </li>
      </ol>
      <h2>What is deleted</h2>
      <p>
        Your account and profile are deleted immediately, and you are removed
        from every game. Orders and messages in games that have already started
        stay in those games, no longer linked to your account.
      </p>
      <PrimaryButton onClick={handleLogIn}>
        Log in to delete your account
      </PrimaryButton>
    </article>
  );
};

export { DeleteAccountInfo };
