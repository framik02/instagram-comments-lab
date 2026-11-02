"""Bind anonymous comment connections to observed request/preloader media IDs."""
import json
from urllib.parse import parse_qs, urlparse

QUERIES = {'PolarisPostCommentsContainerQuery','PolarisPostCommentsPaginationQuery','PolarisPostChildCommentsQuery'}


def nodes(payload):
    stack=[payload]
    budget=200000
    while stack and budget:
        node=stack.pop()
        budget-=1
        yield node
        if isinstance(node,dict):stack.extend(node.values())
        elif isinstance(node,list):stack.extend(node)


def same_media(value, media):
    """Instagram writes the media id both bare and as <media>_<owner>: both name the same post."""
    return value is not None and str(value).split('_')[0]==str(media)


def request_matches(request, media):
    url=urlparse(request.url)
    if request.method!='POST' or url.scheme!='https' or url.hostname not in {'instagram.com','www.instagram.com'} or url.path not in {'/api/graphql','/graphql/query'}:
        return False
    fields=parse_qs(request.post_data or '')
    if fields.get('fb_api_req_friendly_name',[None])[0] not in QUERIES:return False
    try:variables=json.loads(fields.get('variables',['null'])[0])
    except (TypeError,ValueError):return False
    return isinstance(variables,dict) and same_media(variables.get('media_id'),media)


CONTAINER='PolarisPostCommentsContainerQuery'


def prefetched(payloads):
    for node in nodes(payloads):
        if not (isinstance(node,list) and len(node)>=4 and node[0]=='RelayPrefetchedStreamCache' and node[1] in ('add','next')):
            continue
        args=node[3]
        if isinstance(args,list) and len(args)>=2 and isinstance(args[0],str):
            yield args[0],args[1]


def page_subject(payloads, media):
    """True when the page's own media node names the post we asked for."""
    for node in nodes(payloads):
        if isinstance(node,dict) and 'comment_count' in node and str(node.get('pk'))==str(media):
            return True
    return False


def embedded_comments(payloads, media):
    bindings={}
    for node in nodes(payloads):
        if isinstance(node,dict) and node.get('queryName') in QUERIES:
            variables=node.get('variables')
            key=node.get('preloaderID')
            if isinstance(variables,dict) and isinstance(key,str):
                bindings.setdefault(key,set()).add(str(variables.get('media_id')).split('_')[0])
    entries=list(prefetched(payloads))
    for key,payload in entries:
        if bindings.get(key)=={str(media)}:
            yield key,payload
    # Some pages ship the container prefetch without the binding metadata. Attribution then
    # rests on two facts together: the page declares this media as its subject, and there is
    # exactly one comments prefetch, so there is no second post it could belong to.
    container=[entry for entry in entries if CONTAINER in entry[0]]
    if any(key in bindings for key,_ in container):
        return
    if len(container)==1 and page_subject(payloads,media):
        yield container[0]
