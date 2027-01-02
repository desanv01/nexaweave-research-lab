"""Private transfer endpoints. Registered only under the local research bearer boundary."""
import os

from flask import Response, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

from .services.knowledge_transport import _json_object
from .services.research_package import MAX_SIZE, PIN, encode, require, sha, unpack
from .services.research_transfer import TransferError, service

_FIELDS = {"catalog": set(), "export": {"revision", "selection"},
           "replay":{"operation_id","run_id"},
           "search": {"operation_id","text"}, "original":{"operation_id","source_revision"},
           "archive":{"operation_id","sha256"},
           **{key:{"operation_id"} for key in ("status","cancel","resume","open","reexport")}}
_STATUS = {"unauthorized":401, "forbidden":403, "not_found":404, "conflict":409, "invalid_request":400,
           "invalid_bundle":400, "result_too_large":413, "unavailable":503, "inspection_unavailable":503}


def _failure(code):
    return Response(encode({"success":False,"error":{"code":code}}),
                    status=_STATUS[code], content_type="application/json")


def register_transfer_routes(app, settings):
    def transfer(action, graph, expected=None, after=None):
        try:
            if graph != settings.display_graph_id:
                return _failure("not_found")
            reader = "NEXAWEAVE_RECOVERY_READER_OWNER" in os.environ
            if reader and action not in {"inspect", "catalog", "status", "open", "original",
                                         "archive", "search", "replay", "reexport"}:
                return _failure("forbidden")
            archive = action in ("inspect","restore")
            require((action == "restore") == (expected is not None))
            if expected is not None:
                require(PIN.fullmatch(expected))
            limit = MAX_SIZE if archive else 1024 * 1024
            require(not request.args and not request.headers.get("Content-Encoding")
                    and not request.headers.get("Transfer-Encoding")
                    and request.mimetype == ("application/zip" if archive else "application/json")
                    and request.content_length is not None and 0 < request.content_length <= limit)
            request.max_content_length = limit
            raw = request.stream.read(limit+1)
            require(len(raw) == request.content_length)
            if action == "inspect":
                try:
                    result = unpack(raw)[2]
                except ValueError:
                    return _failure("invalid_bundle")
                except Exception:
                    # A local reader failure says nothing about archive validity.
                    # Inspection is inert. No restore intent or receipt exists here.
                    return _failure("inspection_unavailable")
            else:
                with (service(settings, recovery_read=True) if reader else service(settings)) as ops:
                    if action == "restore":
                        result = ops.stage(raw,expected,after)
                    else:
                        body = _json_object(raw)
                        require(action in _FIELDS and type(body) is dict)
                        if action == "export" and "expected" in body:
                            require(set(body) == _FIELDS[action] | {"expected"})
                            require(type(body["expected"]) is str and PIN.fullmatch(body["expected"]))
                        else:
                            require(set(body) == _FIELDS[action])
                        if action == "catalog":
                            result = ops.catalog()
                        elif action == "export":
                            result = ops.export(**body)
                        else:
                            result = ops.operation(action,**body)
            if isinstance(result,bytes):
                package = action in ("export","reexport")
                response = Response(result,content_type="application/zip" if package else "application/octet-stream")
                response.headers["Content-Disposition"] = 'attachment; filename="' + ("project.zip" if package else "record.bin") + '"'
                response.headers["X-Archive-SHA256"] = sha(result)
                response.headers["Access-Control-Expose-Headers"] = "X-Archive-SHA256"
                response.headers["X-Content-Type-Options"] = "nosniff"
                return response
            raw = encode({"success":True, "data":result})
            if len(raw) > (128 if action in ("open","replay") else 4) * 1024 ** 2:
                return _failure("result_too_large")
            return Response(raw,content_type="application/json")
        except TransferError as exc:
            return _failure(exc.code)
        except RequestEntityTooLarge:
            return _failure("result_too_large")
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError,BadRequest) as exc:
            if getattr(exc, "code", None) == "authority_unavailable":
                return _failure("unavailable")
            return _failure("invalid_bundle" if action in ("inspect","restore") else "invalid_request")
        except Exception:
            return _failure("unavailable")

    app.add_url_rule("/api/transfer/<action>/<graph>","research_transfer",transfer,methods=["POST"])
    app.add_url_rule("/api/transfer/restore/<graph>/<expected>","research_restore",transfer,
                     defaults={"action":"restore"},methods=["POST"])
    app.add_url_rule("/api/transfer/restore/<graph>/<expected>/after/<after>","research_restage",
                     transfer,defaults={"action":"restore"},methods=["POST"])
