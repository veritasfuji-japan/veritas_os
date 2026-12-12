package org.veritas.rehearsal;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

import jakarta.ws.rs.Consumes;
import jakarta.ws.rs.HeaderParam;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.PathParam;
import jakarta.ws.rs.core.HttpHeaders;
import jakarta.ws.rs.core.MediaType;
import jakarta.ws.rs.core.Response;
import jakarta.ws.rs.ext.Provider;

import org.keycloak.connections.jpa.JpaConnectionProvider;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.KeycloakSessionFactory;
import org.keycloak.services.managers.AppAuthManager;
import org.keycloak.services.resource.RealmResourceProvider;
import org.keycloak.services.resource.RealmResourceProviderFactory;
import org.keycloak.services.util.MtlsHoKTokenUtil;
import org.keycloak.Config;

/** Disposable, opt-in endpoint for the signed role-grant rehearsal. */
public final class FixtureExecutionFactory implements RealmResourceProviderFactory {
    @Override
    public String getId() {
        return "veritas-fixture-execution";
    }

    @Override
    public RealmResourceProvider create(KeycloakSession session) {
        return new RealmResourceProvider() {
            @Override
            public Object getResource() {
                return new FixtureExecutionResource(session);
            }

            @Override
            public void close() {}
        };
    }

    @Override
    public void init(Config.Scope config) {}

    @Override
    public void postInit(KeycloakSessionFactory factory) {}

    @Override
    public void close() {}

    @Provider
    public static final class FixtureExecutionResource {
        private static final int MAX_AUTHORIZATION_BYTES = 262_144;
        private static final String CALLER_CLIENT = "etr07-executor";
        private static final String EXECUTION_AUDIENCE = "etr07-execution";
        private final KeycloakSession session;

        public FixtureExecutionResource(KeycloakSession session) {
            this.session = session;
        }

        private static Response rejection(Response.Status status) {
            return Response.status(status)
                .type(MediaType.TEXT_PLAIN_TYPE)
                .entity(status.getReasonPhrase())
                .build();
        }

        @POST
        @Path("users/{userId}/roles/{roleId}")
        @Consumes(MediaType.APPLICATION_JSON)
        public Response grant(
            @HeaderParam(HttpHeaders.AUTHORIZATION) String authorizationHeader,
            @PathParam("userId") UUID userId,
            @PathParam("roleId") UUID roleId,
            InputStream body
        ) throws IOException {
            var realm = session.getContext().getRealm();
            if (!"1".equals(System.getenv("ETR07_FIXTURE_EXECUTION_ENABLED"))
                || realm == null || !realm.getName().startsWith("etr07-")) {
                return rejection(Response.Status.NOT_FOUND);
            }
            if (authorizationHeader == null || !authorizationHeader.startsWith("Bearer ")
                || authorizationHeader.length() <= 7 || authorizationHeader.length() > 16_384) {
                return rejection(Response.Status.FORBIDDEN);
            }
            var caller = new AppAuthManager.BearerTokenAuthenticator(session)
                .setAudience(EXECUTION_AUDIENCE)
                .setTokenString(authorizationHeader.substring(7))
                .authenticate();
            if (caller == null || caller.client() == null || !CALLER_CLIENT.equals(caller.client().getClientId())
                || !caller.client().isServiceAccountsEnabled()
                || !caller.client().getId().equals(caller.user().getServiceAccountClientLink())) {
                return rejection(Response.Status.FORBIDDEN);
            }

            var confirmation = caller.token().getConfirmation();
            if (confirmation == null || confirmation.getCertThumbprint() == null
                || !MtlsHoKTokenUtil.verifyTokenBindingWithClientCertificate(
                    caller.token(), session.getContext().getHttpRequest(), session)) {
                return Response.status(Response.Status.UNAUTHORIZED)
                    .header(HttpHeaders.WWW_AUTHENTICATE, "Bearer error=\"invalid_token\"")
                    .build();
            }

            if (body == null) {
                return rejection(Response.Status.BAD_REQUEST);
            }
            byte[] artifact = body.readNBytes(MAX_AUTHORIZATION_BYTES + 1);
            if (artifact.length == 0 || artifact.length > MAX_AUTHORIZATION_BYTES) {
                return rejection(Response.Status.BAD_REQUEST);
            }

            var user = session.users().getUserById(realm, userId.toString());
            var role = session.roles().getRoleById(realm, roleId.toString());
            var client = realm.getClientByClientId("etr07-client");
            if (user == null || role == null || client == null || !role.isClientRole()
                || !role.getName().equals("etr07-role") || !role.getContainerId().equals(client.getId())) {
                return rejection(Response.Status.NOT_FOUND);
            }
            if (user.hasDirectRole(role)) {
                return rejection(Response.Status.CONFLICT);
            }

            var database = session.getProvider(JpaConnectionProvider.class).getEntityManager();
            database.createNativeQuery("SELECT set_config('veritas.fixture_native_authorization', ?1, true)")
                .setParameter(1, new String(artifact, StandardCharsets.UTF_8))
                .getSingleResult();
            user.grantRole(role);
            database.flush();
            return Response.noContent().build();
        }
    }
}
