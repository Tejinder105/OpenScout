import { SettingsWorkspace } from "@/components/settings-workspace";
import { requireAccount } from "@/lib/server/session";

export default async function SettingsPage() {
  return <SettingsWorkspace account={await requireAccount()} />;
}
