import React from "react";
import { AxiosError } from "axios";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { Link, useNavigate } from "react-router";
import { toast } from "sonner";
import { useAuthRegisterCreate } from "../api/generated/endpoints";
import { isRateLimitedError, RATE_LIMITED_MESSAGE } from "../utils/network";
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

const registerSchema = z
  .object({
    email: z.string().email("Please enter a valid email"),
    password: z.string().min(8, "Password must be at least 8 characters"),
    confirmPassword: z.string().min(1, "Please confirm your password"),
    displayName: z.string().min(1, "Display name is required"),
  })
  .refine(data => data.password === data.confirmPassword, {
    message: "Passwords do not match",
    path: ["confirmPassword"],
  });

type RegisterFormValues = z.infer<typeof registerSchema>;

const passwordErrorMessage = (error: unknown) =>
  (error as AxiosError<{ password?: string[] }>).response?.data?.password?.[0];

const Register: React.FC = () => {
  const navigate = useNavigate();
  const registerMutation = useAuthRegisterCreate();

  const form = useForm<RegisterFormValues>({
    resolver: zodResolver(registerSchema),
    defaultValues: {
      email: "",
      password: "",
      confirmPassword: "",
      displayName: "",
    },
  });

  const handleRegister = async (data: RegisterFormValues) => {
    try {
      await registerMutation.mutateAsync({
        data: {
          email: data.email,
          password: data.password,
          displayName: data.displayName,
        },
      });
      navigate("/check-email");
    } catch (error) {
      const passwordError = passwordErrorMessage(error);
      if (passwordError) {
        form.setError("password", { message: passwordError });
      }
      toast.error(
        isRateLimitedError(error) ? RATE_LIMITED_MESSAGE : "Registration failed"
      );
    }
  };

  return (
    <AuthLayout>
      <h1 className="text-base">Create an Account</h1>

      <Form {...form}>
        <form
          id="register-form"
          onSubmit={form.handleSubmit(handleRegister)}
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
          <FormField
            control={form.control}
            name="password"
            render={({ field }) => (
              <FormItem>
                <FormLabel>Password</FormLabel>
                <FormControl>
                  <Input type="password" placeholder="••••••••" {...field} />
                </FormControl>
                <FormMessage />
              </FormItem>
            )}
          />
          <FormField
            control={form.control}
            name="confirmPassword"
            render={({ field }) => (
              <FormItem>
                <FormLabel>Confirm Password</FormLabel>
                <FormControl>
                  <Input type="password" placeholder="••••••••" {...field} />
                </FormControl>
                <FormMessage />
              </FormItem>
            )}
          />
          <FormField
            control={form.control}
            name="displayName"
            render={({ field }) => (
              <FormItem>
                <FormLabel>Display Name</FormLabel>
                <FormControl>
                  <Input placeholder="Your player name" {...field} />
                </FormControl>
                <FormMessage />
              </FormItem>
            )}
          />
          <ScreenFooter>
            <PrimaryButton
              type="submit"
              form="register-form"
              className="w-full"
              disabled={registerMutation.isPending}
            >
              Register
            </PrimaryButton>
          </ScreenFooter>
          <p className="text-xs text-muted-foreground">
            By signing up you agree to the{" "}
            <Link
              to="/code-of-conduct"
              className="text-primary hover:underline"
            >
              Code of Conduct
            </Link>
            .
          </p>
        </form>
      </Form>

      <p className="text-sm text-muted-foreground">
        Already have an account?{" "}
        <Link to="/" className="text-primary hover:underline">
          Sign in
        </Link>
      </p>
    </AuthLayout>
  );
};

export { Register };
