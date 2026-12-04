import { notFound } from "next/navigation";
import { ChatWorkspace } from "@/components/chat-workspace";

export default async function ChatThread({ params }: { params: Promise<{ conversationId: string }> }) {
  const { conversationId } = await params;
  if (!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(conversationId)) notFound();
  return <ChatWorkspace key={conversationId} conversationId={conversationId} />;
}
