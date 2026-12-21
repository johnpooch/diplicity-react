import React from "react";
import { ScreenFooterProvider } from "@/components/ScreenFooter";
import { Avatar, AvatarImage } from "@/components/ui/avatar";

interface AuthLayoutProps {
  children: React.ReactNode;
}

const AuthLayout: React.FC<AuthLayoutProps> = ({ children }) => {
  return (
    <div
      className="flex justify-center items-center h-dvh bg-cover bg-no-repeat pt-[var(--safe-area-top)] pb-[var(--safe-area-bottom)]"
      style={{
        backgroundImage: "url('/login_background.jpg')",
        backgroundPosition: "54%",
      }}
    >
      <ScreenFooterProvider className="px-8 py-4">
        {footer => (
          <div className="flex flex-col max-h-full overflow-hidden bg-background rounded w-80">
            <div className="flex flex-col items-center gap-4 p-8 overflow-y-auto">
              <Avatar className="size-12">
                <AvatarImage src="/otto.png" alt="Diplicity Logo" />
              </Avatar>
              {children}
            </div>
            {footer}
          </div>
        )}
      </ScreenFooterProvider>
    </div>
  );
};

export { AuthLayout };
