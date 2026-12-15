// Route pi's read, write and edit tools through a Prism server. Without PRISM_URL this extension does nothing.
import { createEditToolDefinition, type ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { type TSchema, Type } from "typebox";

export default function (pi: ExtensionAPI) {
	const url = process.env.PRISM_URL;
	if (!url) return;
	const actor = process.env.PRISM_ACTOR || `pi-${process.pid}`;

	async function post(route: string, body: object) {
		const response = await fetch(url + route, {
			method: "POST",
			headers: { "Content-Type": "application/json", Authorization: `Bearer ${process.env.PRISM_TOKEN}` },
			body: JSON.stringify(body),
		});
		if (!response.ok) throw new Error(`Prism server returned ${response.status}`);
		return response.json();
	}

	function tool(name: string, description: string, parameters: TSchema, prepareArguments?: any) {
		pi.registerTool({
			name,
			label: `${name} (prism)`,
			description,
			promptSnippet: description,
			parameters,
			prepareArguments,
			executionMode: "sequential",
			async execute(_id, args, _signal, _onUpdate, ctx) {
				const reply = await post("/tool", { actor, cwd: ctx.cwd, tool: name, args });
				if (reply.rejected) throw new Error(reply.text);
				return { content: [{ type: "text" as const, text: reply.text }], details: undefined };
			},
		});
	}

	const path = Type.String({ description: "Path to the file, relative to the workspace" });
	tool("read", "Read a text file with line numbers", Type.Object({
		path,
		offset: Type.Optional(Type.Number({ description: "First line to read, starting at 1" })),
		limit: Type.Optional(Type.Number({ description: "Maximum number of lines" })),
	}));
	tool("write", "Create or overwrite a file. Read an existing file first", Type.Object({
		path,
		content: Type.String(),
	}));
	// pi's own conversion, for models that send edits as a JSON string or as one object
	const { prepareArguments } = createEditToolDefinition(process.cwd());
	tool("edit", "Replace exact text in a file you have read. Each oldText must match exactly once", Type.Object({
		path,
		edits: Type.Array(Type.Object({ oldText: Type.String(), newText: Type.String() })),
	}), prepareArguments);
	tool("declare_intent", "Declare the files you plan to edit. This replaces your previous declaration", Type.Object({
		paths: Type.Array(Type.String()),
	}));

	pi.on("session_shutdown", async () => {
		await post("/close", { actor }).catch(() => {});
	});
}
