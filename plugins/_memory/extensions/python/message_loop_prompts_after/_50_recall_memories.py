import asyncio
from helpers.extension import Extension
from agent import LoopData
from helpers import dirty_json, errors, log, plugins
from helpers import perf

# Direct import - this extension lives inside the memory plugin
from plugins._memory.helpers import provenance
from plugins._memory.helpers.memory import Memory
from plugins._memory.tools.memory_load import DEFAULT_THRESHOLD as DEFAULT_MEMORY_THRESHOLD


DATA_NAME_TASK = "_recall_memories_task"
DATA_NAME_ITER = "_recall_memories_iter"
SEARCH_TIMEOUT = 30
# Per-entry cap for recalled text injected into every turn's prompt. One
# long solution write-up (full scripts, anchor dumps...) used to take
# thousands of tokens of a small local model's context; the agent can still
# memory_load the full entry when it actually needs it.
RECALL_ENTRY_MAX_CHARS = 1500


def _cap(text: str) -> str:
    text = str(text or "")
    if len(text) <= RECALL_ENTRY_MAX_CHARS:
        return text
    return text[:RECALL_ENTRY_MAX_CHARS].rstrip() + " ... [truncated - memory_load for the full entry]"


def _labelled(doc) -> str:
    # A memory formed in a chat that read outside content is recalled with a
    # marker, so it is weighed as a lead to verify rather than a known fact.
    text = _cap(doc.page_content)
    if (getattr(doc, "metadata", None) or {}).get("trust") == "low":
        return "[low trust - formed after reading outside content; verify before relying on it] " + text
    return text


class RecallMemories(Extension):

    # INTERVAL = 3
    # HISTORY = 10000
    # MEMORIES_MAX_SEARCH = 12
    # SOLUTIONS_MAX_SEARCH = 8
    # MEMORIES_MAX_RESULT = 5
    # SOLUTIONS_MAX_RESULT = 3
    # THRESHOLD = DEFAULT_MEMORY_THRESHOLD

    async def execute(self, loop_data: LoopData = LoopData(), **kwargs):
        if not self.agent:
            return

        set = plugins.get_plugin_config("_memory", self.agent)
        if not set:
            return None

        # turned off in settings?
        if not set["memory_recall_enabled"]:
            return None

        # every X iterations (or the first one) recall memories
        if loop_data.iteration % set["memory_recall_interval"] == 0:

            # show util message right away
            log_item = self.agent.context.log.log(
                type="util",
                heading="Searching memories...",
            )

            task = asyncio.create_task(
                asyncio.wait_for(
                    self.search_memories(loop_data=loop_data, log_item=log_item, **kwargs),
                    timeout=SEARCH_TIMEOUT,
                )
            )
        else:
            task = None

        # set to agent to be able to wait for it
        self.agent.set_data(DATA_NAME_TASK, task)
        self.agent.set_data(DATA_NAME_ITER, loop_data.iteration)

    @perf.tagged("memory_recall")
    async def search_memories(self, log_item: log.LogItem, loop_data: LoopData, **kwargs):
        if not self.agent:
            return

        # cleanup
        extras = loop_data.extras_persistent
        if "memories" in extras:
            del extras["memories"]
        if "solutions" in extras:
            del extras["solutions"]


        set = plugins.get_plugin_config("_memory", self.agent)
        if not set:
            return None
        # try:

        # get system message and chat history for util llm
        try:
            system = self.agent.read_prompt("memory.memories_query.sys.md")

            # # log query streamed by LLM
            # async def log_callback(content):
            #     log_item.stream(query=content)

            # call util llm to summarize conversation
            user_instruction = (
                loop_data.user_message.output_text() if loop_data.user_message else "None"
            )
            history = self.agent.history.output_text()[-set["memory_recall_history_len"]: ]
            message = self.agent.read_prompt(
                "memory.memories_query.msg.md", history=history, message=user_instruction
            )
        except Exception as e:
            err = errors.format_error(e)
            self.agent.context.log.log(
                type="warning", heading="Recall memories extension error:", content=err
            )
            log_item.update(heading="Failed to read memory query prompts")
            return

        # if query preparation by AI is enabled
        if set["memory_recall_query_prep"]:
            try:
                # call util llm to generate search query from the conversation
                query = await self.agent.call_utility_model(
                    system=system,
                    message=message,
                    # callback=log_callback,
                )
                query = query.strip()
                log_item.update(query=query) # no need for streaming here
            except Exception as e:
                err = errors.format_error(e)
                self.agent.context.log.log(
                    type="warning", heading="Recall memories extension error:", content=err
                )
                query = ""

            # no query, no search
            if not query:
                log_item.update(
                    heading="Failed to generate memory query",
                )
                return
        
        # otherwise use the message and history as query
        else:
            query = user_instruction + "\n\n" + history

        # if there is no query (or just dash by the LLM), do not continue
        if not query or len(query) <= 3:
            log_item.update(
                query="No relevant memory query generated, skipping search",
            )
            return

        # get memory database
        db = await Memory.get(self.agent)

        # Hybrid (vector + BM25 keyword, fused) when enabled, else vector-only.
        search = db.search_hybrid if set.get("memory_recall_hybrid", True) else db.search_similarity_threshold

        # search for general memories and fragments
        memories = await search(
            query=query,
            limit=set["memory_recall_memories_max_search"],
            threshold=set["memory_recall_similarity_threshold"],
            filter=f"area == '{Memory.Area.MAIN.value}' or area == '{Memory.Area.FRAGMENTS.value}'",  # exclude solutions
        )

        # search for solutions
        solutions = await search(
            query=query,
            limit=set["memory_recall_solutions_max_search"],
            threshold=set["memory_recall_similarity_threshold"],
            filter=f"area == '{Memory.Area.SOLUTIONS.value}'",  # exclude solutions
        )

        if not memories and not solutions:
            log_item.update(
                heading="No memories or solutions found",
            )
            return

        # if post filtering is enabled
        if set["memory_recall_post_filter"]:
            # assemble an enumerated dict of memories and solutions for AI validation
            mems_list = {i: memory.page_content for i, memory in enumerate(memories + solutions)}

            # call AI to validate the memories
            try:
                filter = await self.agent.call_utility_model(
                    system=self.agent.read_prompt("memory.memories_filter.sys.md"),
                    message=self.agent.read_prompt(
                        "memory.memories_filter.msg.md",
                        memories=mems_list,
                        history=history,
                        message=user_instruction,
                    ),
                )
                filter_inds = dirty_json.try_parse(filter)

                # filter memories and solutions based on filter_inds
                filtered_memories = []
                filtered_solutions = []
                mem_len = len(memories)

                # process each index in filter_inds
                # make sure filter_inds is a list and contains valid integers
                if isinstance(filter_inds, list):
                    for idx in filter_inds:
                        if isinstance(idx, int):
                            if idx < mem_len:
                                # this is a memory
                                filtered_memories.append(memories[idx])
                            else:
                                # this is a solution, adjust index
                                sol_idx = idx - mem_len
                                if sol_idx < len(solutions):
                                    filtered_solutions.append(solutions[sol_idx])

                # replace original lists with filtered ones
                memories = filtered_memories
                solutions = filtered_solutions

            except Exception as e:
                err = errors.format_error(e)
                self.agent.context.log.log(
                    type="warning", heading="Failed to filter relevant memories", content=err
                )
                filter_inds = []


        # limit the number of memories and solutions
        memories = memories[: set["memory_recall_memories_max_result"]]
        solutions = solutions[: set["memory_recall_solutions_max_result"]]

        # log the search result
        log_item.update(
            heading=f"{len(memories)} memories and {len(solutions)} relevant solutions found",
        )

        # provenance: remember when each recalled memory was last useful
        provenance.touch(db, memories + solutions)

        memories_txt = "\n\n".join([_labelled(mem) for mem in memories]) if memories else ""
        solutions_txt = "\n\n".join([_labelled(sol) for sol in solutions]) if solutions else ""

        # log the full results
        if memories_txt:
            log_item.update(memories=memories_txt)
        if solutions_txt:
            log_item.update(solutions=solutions_txt)

        # place to prompt
        if memories_txt:
            extras["memories"] = self.agent.parse_prompt(
                "agent.system.memories.md", memories=memories_txt
            )
        if solutions_txt:
            extras["solutions"] = self.agent.parse_prompt(
                "agent.system.solutions.md", solutions=solutions_txt
            )
