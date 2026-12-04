import { WorkspaceHeader } from "@/components/workspace-header";
import { requireAccount } from "@/lib/server/session";

export default async function WorkspaceLayout({ children }: { children: React.ReactNode }) {
  const account = await requireAccount();
  return <div key={account.id}><WorkspaceHeader />{children}</div>;
}
