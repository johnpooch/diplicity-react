import React from "react";
import { ScreenFooterProvider } from "@/components/ScreenFooter";
import { Avatar, AvatarImage } from "@/components/ui/avatar";

interface AuthLayoutProps {
  children: React.ReactNode;
}

const AuthLayout: React.FC<AuthLayoutProps> = ({ children }) => {
  return (
    <div
      className="flex flex-col h-dvh bg-cover bg-no-repeat pt-[var(--safe-area-top)]"
      style={{
        backgroundImage: "url('/login_background.jpg')",
        backgroundPosition: "54%",
      }}
    >
      <ScreenFooterProvider className="w-80 px-8 pb-[calc(var(--safe-area-bottom)+0.5rem)]">
        {footer => (
          <>
            <div className="flex flex-1 overflow-y-auto">
              <div className="m-auto flex flex-col items-center gap-4 p-8 bg-background rounded w-80">
                <Avatar className="size-12">
                  <AvatarImage src="/otto.png" alt="Diplicity Logo" />
                </Avatar>
                {children}
              </div>
            </div>
            {footer}
          </>
        )}
      </ScreenFooterProvider>
    </div>
  );
};

export { AuthLayout };
