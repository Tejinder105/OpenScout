import { ProfileWorkspace } from "@/components/profile-workspace";
import { requireAccount } from "@/lib/server/session";

export default async function ProfilePage() {
  return <ProfileWorkspace account={await requireAccount()} />;
}
