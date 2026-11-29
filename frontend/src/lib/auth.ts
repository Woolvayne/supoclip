import { betterAuth } from "better-auth";
import { prismaAdapter } from "better-auth/adapters/prisma";
import prisma from "@/lib/prisma";
import { nextCookies } from "better-auth/next-js";
import { getAuthTrustedOrigins } from "@/lib/auth-origins";
import { prepareAccountDeletion } from "@/server/account-deletion";
import { fetchBackend } from "@/server/backend-api";

const disableSignUp = ["1", "true", "yes"].includes(
  (process.env.DISABLE_SIGN_UP ?? "").toLowerCase()
);

export function isEmailAutoConfirmEnabled(
  env: Record<string, string | undefined> = process.env
): boolean {
  const explicit = (
    env.AUTO_CONFIRM_EMAIL ??
    env.NEXT_PUBLIC_AUTO_CONFIRM_EMAIL ??
    ""
  )
    .trim()
    .toLowerCase();
  if (["1", "true", "yes", "on"].includes(explicit)) return true;
  if (["0", "false", "no", "off"].includes(explicit)) return false;
  return (
    (env.SELF_HOST ?? "").trim().toLowerCase() === "true" ||
    (env.NEXT_PUBLIC_SELF_HOST ?? "").trim().toLowerCase() === "true"
  );
}

async function sendPasswordResetEmail(userId: string, url: string) {
  const response = await fetchBackend("/account/password-reset-email", {
    method: "POST",
    userId,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url }),
    cache: "no-store",
  });

  if (!response.ok) {
    const detail = await response.text();
    throw new Error(
      `Backend password reset email failed with ${response.status}: ${detail || "unknown error"}`
    );
  }
}

const trustedOrigins = getAuthTrustedOrigins({
  NEXT_PUBLIC_APP_URL: process.env.NEXT_PUBLIC_APP_URL,
  BETTER_AUTH_URL: process.env.BETTER_AUTH_URL,
  BETTER_AUTH_TRUSTED_ORIGINS: process.env.BETTER_AUTH_TRUSTED_ORIGINS,
  NEXT_PUBLIC_SELF_HOST: process.env.NEXT_PUBLIC_SELF_HOST,
});

export const auth = betterAuth({
  database: prismaAdapter(prisma, {
    provider: "postgresql",
  }),
  databaseHooks: {
    user: {
      create: {
        before: async (user) => {
          if (isEmailAutoConfirmEnabled()) {
            return {
              data: {
                ...user,
                emailVerified: true,
              },
            };
          }
        },
      },
    },
    session: {
      create: {
        after: async (session) => {
          if (!isEmailAutoConfirmEnabled() || !session?.userId) return;
          const userDelegate = (prisma as unknown as {
            user?: { updateMany?: (args: unknown) => Promise<unknown> };
          })?.user;
          if (typeof userDelegate?.updateMany === "function") {
            await userDelegate
              .updateMany({
                where: { id: session.userId, emailVerified: false },
                data: { emailVerified: true },
              })
              .catch(() => undefined);
          }
        },
      },
    },
  },
  user: {
    deleteUser: {
      enabled: true,
      beforeDelete: async (user) => {
        await prepareAccountDeletion(user.id);
      },
    },
    additionalFields: {
      is_admin: {
        type: "boolean",
        input: false,
      },
    },
  },
  trustedOrigins,
  // Over HTTP only; server code can still call auth.api.verifyPassword. A public
  // verify-password would let a stolen session guess the password at the generic
  // rate limit, around the limits of the email change flow, and change-email
  // would skip that flow's codes if it were ever switched on.
  disabledPaths: ["/verify-password", "/change-email"],
  emailVerification: {
    sendOnSignUp: false,
    sendOnSignIn: false,
    expiresIn: 3600,
    sendVerificationEmail: async ({ user, url }) => {
      const response = await fetchBackend("/account/verification-email", {
        method: "POST",
        userId: user.id,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
        cache: "no-store",
      });
      if (!response.ok) {
        // Do not log the verification URL or token.
        throw new Error(`Verification email delivery failed (${response.status})`);
      }
    },
  },
  emailAndPassword: {
    enabled: true,
    disableSignUp,
    revokeSessionsOnPasswordReset: true,
    sendResetPassword: async ({ user, url }) => {
      // Not awaited so response timing doesn't reveal whether an account exists.
      void sendPasswordResetEmail(user.id, url).catch((error) => {
        console.error("Failed to send password reset email", error);
      });
    },
  },
  plugins: [
    nextCookies(), // Enable Next.js cookie handling
  ],
});

export type Session = typeof auth.$Infer.Session;
