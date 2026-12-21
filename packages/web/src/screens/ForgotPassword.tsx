import React, { useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { Link } from "react-router";
import { Mail } from "lucide-react";
import { toast } from "sonner";
import { useAuthPasswordResetCreate } from "@/api/generated/endpoints";
import { isRateLimitedError, RATE_LIMITED_MESSAGE } from "@/utils/network";
import { AuthLayout } from "@/components/AuthLayout";
import { ScreenFooter } from "@/components/ScreenFooter";
import { PrimaryButton } from "@/components/ui/role-buttons";
import { Input } from "@/components/ui/input";
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";

const forgotPasswordSchema = z.object({
  email: z.string().email("Please enter a valid email"),
});

type ForgotPasswordFormValues = z.infer<typeof forgotPasswordSchema>;

const ForgotPassword: React.FC = () => {
  const [submitted, setSubmitted] = useState(false);
  const mutation = useAuthPasswordResetCreate();

  const form = useForm<ForgotPasswordFormValues>({
    resolver: zodResolver(forgotPasswordSchema),
    defaultValues: { email: "" },
  });

  const handleSubmit = async (data: ForgotPasswordFormValues) => {
    try {
      await mutation.mutateAsync({ data: { email: data.email } });
      setSubmitted(true);
    } catch (error) {
      toast.error(
        isRateLimitedError(error)
          ? RATE_LIMITED_MESSAGE
          : "Failed to send reset link"
      );
    }
  };

  return (
    <AuthLayout>
      {submitted ? (
        <>
          <Mail className="size-10 text-muted-foreground" />
          <h1 className="text-base">Check your email</h1>
          <p className="text-sm text-muted-foreground text-center">
            If an account exists with that email, we&apos;ve sent a password
            reset link.
          </p>
        </>
      ) : (
        <>
          <h1 className="text-base">Forgot password?</h1>
          <p className="text-sm text-muted-foreground text-center">
            Enter your email and we&apos;ll send you a link to reset your
            password.
          </p>

          <Form {...form}>
            <form
              id="forgot-password-form"
              onSubmit={form.handleSubmit(handleSubmit)}
              className="w-full space-y-4"
            >
              <FormField
                control={form.control}
                name="email"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>Email</FormLabel>
                    <FormControl>
                      <Input
                        type="email"
                        placeholder="you@example.com"
                        {...field}
                      />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />
              <ScreenFooter>
                <PrimaryButton
                  type="submit"
                  form="forgot-password-form"
                  className="w-full"
                  disabled={mutation.isPending}
                >
                  Send Reset Link
                </PrimaryButton>
              </ScreenFooter>
            </form>
          </Form>
        </>
      )}

      <Link to="/" className="text-sm text-primary hover:underline">
        Back to Sign In
      </Link>
    </AuthLayout>
  );
};

export { ForgotPassword };
