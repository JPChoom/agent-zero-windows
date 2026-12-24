from helpers.tool import Tool, Response
from helpers import parallel_tools, untrusted_content
from plugins._memory.helpers.provenance import EXTERNAL_SOURCES
from helpers.strings import sanitize_string


class ParallelTool(Tool):
    async def before_execution(self, **kwargs):
        self.log = None

    async def after_execution(self, response: Response, **kwargs):
        text = sanitize_string(response.message.strip())
        self.agent.hist_add_tool_result(
            self.name,
            text,
            **(response.additional or {}),
        )

    @staticmethod
    def _results(results: list) -> Response:
        """The jobs' answers come to this chat as they were given, so this answer
        is outside text if any of them is: parallel itself is a trusted tool."""
        sources = []
        for result in results:
            declared = str(result.pop("outside_source", "") or "")
            name = str(result.get("tool_name") or "")
            brought = result.get("result") or result.get("error")
            if brought and (declared or not untrusted_content.is_trusted_tool(name)):
                sources.append(declared or name)
        response = Response(message=parallel_tools.format_parallel_results(results), break_loop=False)
        if sources:
            # one that counts against memory trust names the whole answer
            external = next((s for s in sources if s in EXTERNAL_SOURCES or "." in s), "")
            response.additional = {untrusted_content.OUTSIDE_SOURCE: external or "parallel"}
        return response

    async def execute(self, **kwargs) -> Response:
        args = {**self.args, **kwargs}
        action = str(args.get("action") or "").strip().lower()

        try:
            timeout = parallel_tools.coerce_timeout(args.get("timeout"))
            job_ids = parallel_tools.normalize_job_ids(args.get("job_ids"))

            if action == "cancel":
                results = await parallel_tools.cancel_parallel_jobs(self.agent, job_ids)
                return self._results(results)

            raw_calls = parallel_tools.extract_tool_calls(args)
            started_jobs = []
            if raw_calls is not None:
                calls = parallel_tools.normalize_parallel_tool_calls(raw_calls)
                started_jobs = await parallel_tools.start_parallel_jobs(self.agent, calls)

            started_job_ids = [job.id for job in started_jobs]
            all_job_ids = [*job_ids, *started_job_ids]

            if not all_job_ids:
                return Response(
                    message=(
                        "Error: provide `tool_calls` to start parallel jobs, "
                        "or `job_ids` to await/cancel existing jobs."
                    ),
                    break_loop=False,
                )

            wait_default = action not in {"start", "background", "collect"}
            wait = parallel_tools.coerce_bool(args.get("wait"), wait_default)
            if action in {"await", "wait"}:
                wait = True

            if not wait:
                if not started_jobs and not job_ids:
                    return Response(
                        message="Error: `wait: false` requires `tool_calls` to start new jobs.",
                        break_loop=False,
                    )
                if not job_ids:
                    return Response(
                        message=parallel_tools.format_started_jobs(started_jobs),
                        break_loop=False,
                    )
                results = await parallel_tools.await_parallel_jobs(
                    self.agent,
                    all_job_ids,
                    timeout=timeout,
                    collect=True,
                    wait=False,
                )
                return self._results(results)

            results = await parallel_tools.await_parallel_jobs(
                self.agent,
                all_job_ids,
                timeout=timeout,
                collect=True,
                wait=True,
            )
            return self._results(results)
        except ValueError as exc:
            return Response(message=f"Error: {exc}", break_loop=False)
