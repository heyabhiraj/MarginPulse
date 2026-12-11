import { Icon } from "./Icon";
import type { Deal } from "../lib/types";

/**
 * The MCP server acts as an API principal named `agent:mcp` (mcp-server/server.py), so an actor is the AI agent when
 * its kind says so or its name carries the `agent:` prefix — deals record `requester_kind: "agent"`, audit rows don't.
 */
export const isAgentActor = (kind: string, actor: string) => kind === "agent" || actor.startsWith("agent:");

/** Who asked (S2 deal history, S3 lists): "AI agent" (robot) for MCP requests, "API · key" for API keys, `sales@` for people. */
export function Actor({ deal }: { deal: Pick<Deal, "requester_kind" | "requested_by"> }) {
  if (isAgentActor(deal.requester_kind, deal.requested_by)) {
    return (
      <span className="actor agent" title={deal.requested_by}>
        <Icon name="robot" />
        AI agent
      </span>
    );
  }
  if (deal.requester_kind === "api") {
    return (
      <span className="actor">
        <Icon name="plug" />
        API · {deal.requested_by.replace(/^api:/, "")}
      </span>
    );
  }
  const who = deal.requested_by.includes("@") ? `${deal.requested_by.split("@")[0]}@` : deal.requested_by;
  return (
    <span className="actor" title={deal.requested_by}>
      <Icon name="user" />
      {who}
    </span>
  );
}
